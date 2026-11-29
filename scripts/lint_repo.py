# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0

"""Structural lint over CI configuration and repository hygiene.

These checks police the *shape* of the repository — the workflows, the pytest
configuration, the pins and the documents that point at CI jobs — rather than
product behaviour. Each one closes a gap that is silent by construction: a test
that runs nowhere, a release lane quietly gutted, a pin copied into five files,
a comment naming an enforcer that no longer exists. A green build cannot show
any of them, so they are asserted here.

They used to be pytest modules under ``tests/release`` (and one under
``tests/component_store/corpus``). They live here so they run in the cheap ``docs + license
headers`` CI job, which runs on every pull request including docs-only and
web-only ones; ``tests/release/test_lint_repo.py`` proves each rule fires.

Usage::

    uv run python scripts/lint_repo.py              # every rule; exit 1 on a violation
    uv run python scripts/lint_repo.py --list       # the rule list
    uv run python scripts/lint_repo.py --rule ID    # one rule (repeatable)
    uv run python scripts/lint_repo.py --root DIR   # lint another checkout

Every rule is a function ``(Repo) -> list[str]`` returning violation messages;
an exception while evaluating a rule (a job that vanished, a file that is
missing) is itself reported as a violation of that rule.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tomllib
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]

#: PyYAML resolves the bare key ``on`` to the boolean ``True`` (YAML 1.1).
ON = True

#: Directories never walked when looking for test modules.
_SKIP_PARTS = frozenset({"node_modules", ".git", ".venv", "__pycache__", "dist"})

#: Modules excluded from the marker and ``@settings`` censuses, each with why.
_CENSUS_EXEMPT: dict[str, str] = {
    "tests/release/test_lint_repo.py": "quotes the marker and decorator as fixture text",
    "tests/release/test_test_hygiene.py": "omits `deadline` on purpose to prove the profile",
}


# ==========================================================================
# repository access


@dataclass
class Repo:
    """A checkout, with cached parsed views of the files the rules read."""

    root: Path
    _yaml: dict[str, dict[str, Any]] = field(default_factory=dict[str, dict[str, Any]])

    def text(self, relative: str) -> str:
        return (self.root / relative).read_text(encoding="utf-8")

    def exists(self, relative: str) -> bool:
        return (self.root / relative).is_file()

    def workflow(self, name: str) -> dict[str, Any]:
        if name not in self._yaml:
            loaded = yaml.safe_load(self.text(f".github/workflows/{name}"))
            if not isinstance(loaded, dict):
                raise ValueError(f".github/workflows/{name} is not a YAML mapping")
            self._yaml[name] = loaded  # type: ignore[assignment]
        return self._yaml[name]

    def workflow_names(self) -> list[str]:
        return sorted(p.name for p in (self.root / ".github" / "workflows").glob("*.yml"))

    def pyproject(self) -> dict[str, Any]:
        return tomllib.loads(self.text("pyproject.toml"))

    def pytest_ini(self) -> dict[str, Any]:
        section: dict[str, Any] = self.pyproject()["tool"]["pytest"]["ini_options"]
        return section

    def test_modules(self) -> list[str]:
        """Every ``test_*.py`` in the checkout, relative, minus vendored trees."""
        found: list[str] = []
        for path in self.root.rglob("test_*.py"):
            relative = path.relative_to(self.root)
            if any(part in _SKIP_PARTS for part in relative.parts):
                continue
            found.append(relative.as_posix())
        return sorted(found)

    def test_directories(self) -> set[str]:
        return {str(Path(m).parent.as_posix()) for m in self.test_modules()}


def job(doc: dict[str, Any], name: str) -> dict[str, Any]:
    jobs = doc["jobs"]
    if name not in jobs:
        raise KeyError(f"job `{name}` is gone; the clause it carried is unproven")
    found: dict[str, Any] = jobs[name]
    return found


def steps(job_def: dict[str, Any]) -> list[dict[str, Any]]:
    return [s for s in job_def.get("steps", []) or [] if isinstance(s, dict)]


def script(job_def: dict[str, Any]) -> str:
    """Every ``run:`` body in the job, concatenated."""
    return "\n".join(str(s["run"]) for s in steps(job_def) if "run" in s)


def uses(job_def: dict[str, Any]) -> list[str]:
    return [str(s["uses"]) for s in steps(job_def) if "uses" in s]


def _under(directory: str, root: str) -> bool:
    return directory == root or directory.startswith(f"{root}/")


class PytestStep(NamedTuple):
    job: str
    command: str


def pytest_steps(repo: Repo) -> list[PytestStep]:
    """``(job display name, command)`` for every ``uv run pytest`` in ci.yml."""
    found: list[PytestStep] = []
    for job_id, job_def in repo.workflow("ci.yml")["jobs"].items():
        name = str(job_def.get("name", job_id))
        for step in steps(job_def):
            if "run" not in step:
                continue
            body = " ".join(str(step["run"]).split())
            for command in re.findall(r"uv run pytest [^\n;&|]*", body):
                found.append(PytestStep(name, command.strip()))
    return found


def pytest_paths(command: str) -> list[str]:
    """The positional path arguments of a ``uv run pytest ...`` command."""
    paths: list[str] = []
    skip = False
    # A quoted argument (`-m "not slow and ..."`) is one token, not several.
    for token in re.sub(r'"[^"]*"', "QUOTED", command).split()[3:]:
        if skip:
            skip = False
            continue
        if token in {"-k", "-m"}:
            skip = True
            continue
        if token.startswith("-") or token == "QUOTED":
            continue
        paths.append(token.split("::")[0].rstrip("/"))
    return paths


# ==========================================================================
# rules: test collection and markers (J-mirrors-and-dx-22, -30, -18, -13)

#: Directories that hold ``test_*.py`` but are deliberately not collected by
#: ``testpaths``, each with the reason. An entry with no reason is an oversight.
UNCOLLECTED: dict[str, str] = {
    "spikes": "frozen Stage S evidence, not a suite (see [tool.ruff] extend-exclude)",
}

#: Directories collected by ``testpaths`` that no CI job names. Empty on purpose:
#: an entry here is a suite that runs on nobody's machine but a developer's.
UNGATED: dict[str, str] = {}


def test_dirs_collected(repo: Repo) -> list[str]:
    """Every directory holding tests is inside ``testpaths`` or excused by name;
    ``bench`` stays out of ``testpaths`` until it has tests."""
    out: list[str] = []
    configured = [str(e) for e in repo.pytest_ini()["testpaths"]]
    stray = sorted(
        d
        for d in repo.test_directories()
        if not any(_under(d, r) for r in configured) and not any(_under(d, r) for r in UNCOLLECTED)
    )
    if stray:
        out.append(
            f"these directories hold tests that a bare `pytest` never collects: {stray}. "
            "Add them to [tool.pytest.ini_options] testpaths, or to UNCOLLECTED here "
            "with the reason."
        )
    if "bench" in configured:
        out.append("`bench` is in testpaths; it is documented as absent until it has tests")
    if any(_under(d, "bench") for d in repo.test_directories()):
        out.append("bench has tests now: add it to testpaths and drop this check")
    return out


def test_dirs_gated(repo: Repo) -> list[str]:
    """Every directory holding tests is named by some ci.yml pytest step."""
    named = {p for s in pytest_steps(repo) for p in pytest_paths(s.command)}
    # The sharded server job selects its files with `ls server/tests/test_*.py`.
    for step in (s for j in repo.workflow("ci.yml")["jobs"].values() for s in steps(j)):
        named.update(re.findall(r"ls (\S+)/test_\*\.py", str(step.get("run", ""))))
    ungated: set[str] = set()
    for directory in repo.test_directories():
        if any(_under(directory, r) for r in UNCOLLECTED):
            continue
        if any(_under(directory, p) for p in named):
            continue
        if any(p.startswith(f"{directory}/") for p in named):
            continue  # a job names individual modules inside the directory
        ungated.add(directory)
    extra = sorted(ungated - set(UNGATED))
    if extra:
        return [f"these test directories are named by no ci.yml pytest step: {extra}"]
    return []


def _pinned_modules(repo: Repo) -> set[str]:
    return {
        m
        for m in repo.test_modules()
        if m not in _CENSUS_EXEMPT and "pytest.mark.pinned_image" in repo.text(m)
    }


def pinned_image_marker(repo: Repo) -> list[str]:
    """The ``pinned_image`` marker is declared, used, deselected by default and by
    every stock lane, selected for every marked module by a pinned-image lane, and
    no lane deselects by an ``--ignore=`` path list."""
    out: list[str] = []
    ini = repo.pytest_ini()
    if not any(str(e).startswith("pinned_image:") for e in ini.get("markers", [])):
        out.append("pyproject.toml declares no `pinned_image:` marker")
    pinned = _pinned_modules(repo)
    if not pinned:
        out.append("no test module carries pytest.mark.pinned_image; the selector asserts nothing")
    addopts = str(ini.get("addopts", ""))
    if "not pinned_image" not in addopts:
        out.append(
            "pyproject.toml's default -m no longer deselects pinned_image, so the first "
            "command CONTRIBUTING.md gives is red off the pinned image (J-mirrors-and-dx-18)"
        )
    if "not slow" not in addopts:
        out.append("pyproject.toml's default -m no longer deselects `slow`")
    covered: set[str] = set()
    for s in pytest_steps(repo):
        paths = pytest_paths(s.command)
        if "--ignore=" in s.command:
            out.append(
                f"{s.job!r} deselects by path: {s.command!r}. A path list is a second, "
                "hand-maintained copy of which tests are image-scoped"
            )
        if "pinned image" in s.job:
            selection = re.search(r"-m\s+\"?([A-Za-z_ ]+)\"?", s.command)
            if selection and "pinned_image" in selection.group(1):
                covered.update(m for m in pinned for p in paths if _under(m, p))
            continue
        # No explicit `-m` is correct (the default deselects). An explicit `-m`
        # REPLACES the default, so it must spell the deselection itself.
        selection = re.search(r'-m\s+"([^"]+)"', s.command)
        if selection is None or "not pinned_image" in selection.group(1):
            continue
        touches = sorted(m for m in pinned for p in paths if _under(m, p))
        if touches:
            out.append(
                f"the stock lane {s.job!r} collects {touches} under an explicit `-m` "
                f"that does not deselect pinned_image: {s.command!r}"
            )
    missing = sorted(pinned - covered)
    if missing:
        out.append(f"these renderer-pinned modules run in no pinned-image lane: {missing}")
    return out


#: ``@settings`` blocks that still omit ``deadline``, each with the reason.
#: Debt, not a decision; self-clearing (an entry whose file is fixed is an error).
SETTINGS_DEBT: dict[str, str] = {
    "core/tests/test_render_palette.py": "one-keyword edit pending, see J-mirrors-and-dx-13",
}

_SETTINGS_RE = re.compile(r"@settings\((?P<body>[^)]*)\)", re.MULTILINE | re.DOTALL)


def hypothesis_deadline(repo: Repo) -> list[str]:
    """No ``@settings`` block omits ``deadline`` unless listed in SETTINGS_DEBT,
    and no SETTINGS_DEBT entry outlives its defect."""
    offenders: dict[str, int] = {}
    for module in repo.test_modules():
        if module in _CENSUS_EXEMPT:
            continue
        text = repo.text(module)
        if "@settings(" not in text:
            continue
        bad = sum(1 for m in _SETTINGS_RE.finditer(text) if "deadline" not in m.group("body"))
        if bad:
            offenders[module] = bad
    out: list[str] = []
    unexcused = {k: v for k, v in offenders.items() if k not in SETTINGS_DEBT}
    if unexcused:
        out.append(
            "these @settings blocks omit `deadline`, so a descheduled example on a loaded "
            f"runner reds the build for a reason unrelated to the property: {unexcused}"
        )
    stale = sorted(k for k in SETTINGS_DEBT if k not in offenders)
    if stale:
        out.append(
            f"SETTINGS_DEBT excuses a file that no longer omits `deadline`: {stale}. "
            "Delete the entry so it cannot silently excuse the next one."
        )
    return out


# ==========================================================================
# rules: tool configuration (J-mirrors-and-dx-26, -27, -34)


def lint_steps_take_no_paths(repo: Repo) -> list[str]:
    """ruff and pyright in `lint + type` take no path arguments (pyproject.toml
    is the sole declaration of what they cover)."""
    runs = [str(s["run"]) for s in steps(job(repo.workflow("ci.yml"), "lint-type")) if "run" in s]
    calls = [line.strip() for line in runs if re.search(r"\b(ruff|pyright)\b", line)]
    if not calls:
        return ["the lint-type job runs neither ruff nor pyright"]
    out: list[str] = []
    for line in calls:
        remainder = re.sub(r"^uv run (ruff (check|format)|pyright)\b", "", line).strip()
        arguments = [t for t in remainder.split() if not t.startswith("-")]
        if arguments not in ([], ["."]):
            out.append(f"{line!r} narrows the target by hand; pyproject.toml is the declaration")
    return out


def ruff_exclusions_justified(repo: Repo) -> list[str]:
    """Every ruff ``extend-exclude`` entry is named in the comment block above it."""
    text = repo.text("pyproject.toml")
    start = text.index("extend-exclude = [")
    block: list[str] = []
    for line in reversed(text[:start].splitlines()):
        if not line.startswith("#"):
            break
        block.append(line)
    justification = "\n".join(block)
    if not justification:
        return ["ruff's extend-exclude list has no comment block above it"]
    excluded = repo.pyproject()["tool"]["ruff"]["extend-exclude"]
    bad = [e for e in excluded if str(e).strip("*.").rstrip("/") not in justification]
    if bad:
        return [f"these ruff exclusions are not named in the comment block above the list: {bad}"]
    return []


#: The workflows that declare a pnpm version of their own.
PIN_WORKFLOWS: tuple[str, ...] = ("ci.yml", "release.yml", "bench.yml")
#: The Node packages whose ``packageManager`` field is the pin's source.
PIN_MANIFESTS: tuple[str, ...] = ("agent/package.json", "web/package.json")


def pnpm_pin_agrees(repo: Repo) -> list[str]:
    """The pnpm pin is identical in both manifests and all three workflows; the
    pinned image's divergence is documented; the declined derivation is recorded."""
    out: list[str] = []
    found: dict[str, str] = {}
    for manifest in PIN_MANIFESTS:
        name, _, version = str(json.loads(repo.text(manifest))["packageManager"]).partition("@")
        if name != "pnpm":
            out.append(f"{manifest} pins {name!r}, not pnpm")
        found[manifest] = version
    expected = found[PIN_MANIFESTS[0]]
    for workflow in PIN_WORKFLOWS:
        env = repo.workflow(workflow).get("env") or {}
        if "PNPM_VERSION" not in env:
            out.append(f"{workflow} declares no PNPM_VERSION")
            continue
        found[workflow] = str(env["PNPM_VERSION"])
    off = {k: v for k, v in found.items() if v != expected}
    if off:
        out.append(
            f"agent/package.json pins pnpm {expected}; these disagree: {off}. "
            "The pin has one source (docs/install.md)."
        )
    readme = repo.text("docker/ci/README.md")
    if "corepack prepare" not in readme:
        out.append(
            "docker/ci/README.md no longer records that the pinned lane activates the "
            "repository pin (`corepack prepare`), the reason the image may differ"
        )
    ci = repo.text(".github/workflows/ci.yml")
    if "Derivation was CONSIDERED and declined" not in ci[: ci.index('PNPM_VERSION: "')]:
        out.append(
            "ci.yml's PNPM_VERSION note no longer records that deriving the pin into "
            "$GITHUB_ENV was considered and declined"
        )
    for workflow in ("release.yml", "bench.yml"):
        text = repo.text(f".github/workflows/{workflow}")
        line = next((x for x in text.splitlines() if x.strip().startswith("PNPM_VERSION:")), "")
        if "ci.yml" not in line:
            out.append(f"{workflow}'s PNPM_VERSION line no longer points at ci.yml's note")
    return out


_REFERENCE_RE = re.compile(
    r"\b((?:tests|scripts|core|server|opstore|contract|bench|web|agent|docker)"
    r"/[\w./-]+\.py)(?:\s*::\s*(\w+))?"
)
#: Files whose ``#`` comments cite the code that enforces them.
_COMMENTED = (
    "pyproject.toml",
    "opstore/pyproject.toml",
    ".github/workflows/ci.yml",
    ".github/workflows/bench.yml",
    ".github/workflows/release.yml",
    ".github/workflows/ci-image.yml",
)
#: Documents where every path named in prose is a promise to a reader.
_PROSE = ("CONTRIBUTING.md",)


def _comment_text(source: str) -> str:
    """Blank every non-comment character, preserving offsets (so a reference
    wrapped across two comment lines still reads as one token)."""
    kept: list[str] = []
    for line in source.splitlines():
        stripped = line.lstrip()
        kept.append(line.replace("#", " ", 1) if stripped.startswith("#") else " " * len(line))
    return "\n".join(kept)


def governing_comment_references(repo: Repo) -> list[str]:
    """Every ``path.py`` (and ``path.py::name``) cited in a governing file's
    comments, or in CONTRIBUTING.md, exists."""
    out: list[str] = []
    sources: list[tuple[str, str]] = []
    for member in _COMMENTED:
        if member.endswith("ci-image.yml") and not repo.exists(member):
            continue  # ci-image.yml is optional; the rest are not
        sources.append((member, _comment_text(repo.text(member))))
    sources += [(m, repo.text(m)) for m in _PROSE]
    for member, text in sources:
        for match in _REFERENCE_RE.finditer(text):
            named, function = match.group(1), match.group(2)
            line = text[: match.start()].count("\n") + 1
            if not repo.exists(named):
                out.append(f"{member} line {line}: {named} does not exist")
            elif function and f"def {function}(" not in repo.text(named):
                out.append(f"{member} line {line}: {named} has no {function}")
    return out


# ==========================================================================
# rules: what CI jobs must provision and require (J-mirrors-and-dx-25, -32, -17)


def bootstrap_lanes(repo: Repo) -> list[str]:
    """The docs job runs ``bootstrap.sh --check``; the bootstrap job is a bare
    checkout that runs the script, then pytest, with the sidecar required."""
    out: list[str] = []
    ci = repo.workflow("ci.yml")
    if "bootstrap.sh --check" not in script(job(ci, "docs")):
        out.append("the docs job no longer runs `bootstrap.sh --check` (J-mirrors-and-dx-32)")
    lane = job(ci, "bootstrap")
    if any("setup-uv" in u for u in uses(lane)):
        out.append("the bootstrap lane pre-installs uv; the point of the lane is a BARE checkout")
    if any("pnpm/action-setup" in u for u in uses(lane)):
        out.append("the bootstrap lane pre-installs pnpm, which the script must resolve")
    body = script(lane)
    if "./scripts/bootstrap.sh" not in body:
        out.append("the bootstrap lane no longer runs ./scripts/bootstrap.sh")
    if "pytest" not in body:
        out.append("the bootstrap lane asserts nothing: a sidecar-backed suite must PASS after it")
    if (lane.get("env") or {}).get("HEPHAESTUS_REQUIRE_SIDECAR") != "1":
        out.append(
            "the bootstrap lane lacks HEPHAESTUS_REQUIRE_SIDECAR=1, so its closing suite "
            "can skip every sidecar-backed assertion and still go green (J-mirrors-and-dx-25)"
        )
    return out


def require_env_on_provisioned_jobs(repo: Repo) -> list[str]:
    """A ci.yml job that installs Node (or bubblewrap) and runs pytest sets
    HEPHAESTUS_REQUIRE_SIDECAR=1 (or HEPHAESTUS_REQUIRE_BWRAP=1)."""
    out: list[str] = []
    for job_id, job_def in repo.workflow("ci.yml")["jobs"].items():
        body = script(job_def)
        if "pytest" not in body:
            continue
        env = job_def.get("env") or {}
        installs_node = any("setup-node" in u for u in uses(job_def))
        if installs_node and env.get("HEPHAESTUS_REQUIRE_SIDECAR") != "1":
            out.append(
                f"{job_id}: installs Node and runs pytest without "
                "HEPHAESTUS_REQUIRE_SIDECAR=1, so a bridge suite can skip in silence"
            )
        installs_bwrap = "apt-get install" in body and "bubblewrap" in body
        if installs_bwrap and env.get("HEPHAESTUS_REQUIRE_BWRAP") != "1":
            out.append(
                f"{job_id}: installs bubblewrap and runs pytest without "
                "HEPHAESTUS_REQUIRE_BWRAP=1, so a sandbox suite can skip in silence"
            )
    return out


#: ``hephaestus.testing.sidecar.SKIP_BUILD_ENV`` (the thin test pins equality).
SKIP_BUILD_ENV = "HEPHAESTUS_SKIP_SIDECAR_BUILD"


def _workflow_jobs(repo: Repo) -> Iterator[tuple[str, str, dict[str, Any]]]:
    for name in repo.workflow_names():
        for job_id, job_def in (repo.workflow(name).get("jobs") or {}).items():
            if isinstance(job_def, dict):
                yield name, str(job_id), job_def  # type: ignore[misc]


def sidecar_digest_recorded(repo: Repo) -> list[str]:
    """Every job that sets HEPHAESTUS_SKIP_SIDECAR_BUILD=1 records the sidecar
    source digest first, and every recording step follows a staging step."""

    def sets_skip(scope: object) -> bool:
        return isinstance(scope, dict) and str(scope.get(SKIP_BUILD_ENV, "")) == "1"  # type: ignore[union-attr]

    out: list[str] = []
    for workflow, name, job_def in _workflow_jobs(repo):
        job_steps = steps(job_def)
        recorded_by = next(
            (
                i
                for i, s in enumerate(job_steps)
                if "hephaestus.testing.sidecar" in str(s.get("run", ""))
            ),
            None,
        )
        for index, step in enumerate(job_steps):
            if not (sets_skip(step.get("env")) or sets_skip(job_def.get("env"))):
                continue
            if recorded_by is None or recorded_by > index:
                out.append(
                    f"{workflow}:{name} step {index + 1} sets {SKIP_BUILD_ENV}=1 with no earlier "
                    "`python -m hephaestus.testing.sidecar` step, so the staged sidecar's "
                    "freshness is unknown there (J-mirrors-and-dx-17)"
                )
        for index, step in enumerate(job_steps):
            body = str(step.get("run", ""))
            if "hephaestus.testing.sidecar" not in body:
                continue
            earlier = "\n".join(str(s.get("run", "")) for s in job_steps[:index])
            if "stage_sidecar.py" not in body and "stage_sidecar.py" not in earlier:
                out.append(
                    f"{workflow}:{name} step {index + 1} records a sidecar source digest with "
                    "no `scripts/stage_sidecar.py` staging ahead of it"
                )
    return out


def stage11_lane(repo: Repo) -> list[str]:
    """`component store (11A-11C)` provisions bubblewrap, userns and Mesa, and
    deliberately no Node (PARTS_STORE.md §Gates)."""
    jobs = repo.workflow("ci.yml")["jobs"]
    lane = next((j for j in jobs.values() if j.get("name") == "component store (11A-11C)"), None)
    if lane is None:
        return ["ci.yml has no job named `component store (11A-11C)`"]
    out: list[str] = []
    body = script(lane)
    for needed in ("bubblewrap", "apparmor_restrict_unprivileged_userns", "libgl1-mesa-dri"):
        if needed not in body:
            out.append(f"`component store (11A-11C)` no longer provisions {needed}")
    if any("setup-node" in u or "pnpm" in u for u in uses(lane)):
        out.append(
            "`component store (11A-11C)` installs Node; add it only with the clause that needs it"
        )
    return out


def doc_tests_list(repo: Repo) -> list[str]:
    """Every file the `doc tests` job names exists."""
    out: list[str] = []
    for step in pytest_steps(repo):
        if step.job != "doc tests":
            continue
        out += [
            f"the `doc tests` job names {p}, which does not exist"
            for p in pytest_paths(step.command)
            if not (repo.root / p).exists()
        ]
    return out


# ==========================================================================
# rules: workflow-wide


def workflow_safety(repo: Repo) -> list[str]:
    """No workflow uses ``pull_request_target`` (mission rule 8), and every
    action is pinned, to one version across all workflows."""
    out: list[str] = []
    versions: dict[str, set[str]] = {}
    for name in repo.workflow_names():
        code = "\n".join(
            line
            for line in repo.text(f".github/workflows/{name}").splitlines()
            if not line.lstrip().startswith("#")
        )
        if "pull_request_target" in code or "pull_request_target" in (
            repo.workflow(name).get(ON) or {}
        ):
            out.append(f"{name} uses pull_request_target (mission rule 8)")
        for job_def in repo.workflow(name)["jobs"].values():
            for spec in uses(job_def):
                action, _, ref = spec.partition("@")
                if not ref:
                    out.append(f"{name}: {spec} is unpinned")
                versions.setdefault(action, set()).add(ref)
    mixed = {a: sorted(v) for a, v in versions.items() if len(v) > 1}
    if mixed:
        out.append(f"actions pinned to different versions across workflows: {mixed}")
    return out


def run_blocks_valid_shell(repo: Repo) -> list[str]:
    """``bash -n`` accepts every ``run:`` body (``${{ }}`` substituted first)."""
    out: list[str] = []
    for workflow, job_id, job_def in _workflow_jobs(repo):
        for index, step in enumerate(steps(job_def), start=1):
            body = step.get("run")
            if not body:
                continue
            text = re.sub(r"\$\{\{[^}]*\}\}", "GHA_EXPRESSION", str(body))
            done = subprocess.run(
                ["bash", "-n"], input=text, text=True, capture_output=True, check=False
            )
            if done.returncode != 0:
                out.append(
                    f"{workflow}:{job_id} step {step.get('name') or index!r} is not valid shell: "
                    f"{done.stderr.strip()}"
                )
    return out


# ==========================================================================
# rules: release.yml (G7H's clean-machine matrix)

#: The lanes after the 2026-08-13 amendment; lane-c is DEFERRED post-v0.1.
LANES = ("lane-a", "lane-b", "lane-d")


def _require(out: list[str], condition: bool, message: str) -> None:
    if not condition:
        out.append(message)


def release_workflow_shape(repo: Repo) -> list[str]:
    """release.yml holds no write permission, triggers on dispatch and ``v*``
    tags only, and pins the same toolchain as ci.yml."""
    out: list[str] = []
    release = repo.workflow("release.yml")
    text = repo.text(".github/workflows/release.yml")
    _require(
        out,
        release.get("permissions") == {"contents": "read", "checks": "read"},
        f"release.yml permissions must be contents+checks read, got {release.get('permissions')}",
    )
    for banned in ("actions/create-release", "git tag", "git push"):
        _require(out, banned not in text, f"release.yml contains `{banned}`; it verifies only")
    triggers = release[ON]
    _require(out, "workflow_dispatch" in triggers, "release.yml lost workflow_dispatch")
    _require(
        out,
        (triggers.get("push") or {}).get("tags") == ["v*"],
        "release.yml must trigger on push of tags ['v*']",
    )
    _require(out, "pull_request" not in triggers, "release.yml is not a per-PR gate; ci.yml is")
    ci = repo.workflow("ci.yml")
    for key in ("UV_PYTHON", "NODE_VERSION", "PNPM_VERSION"):
        _require(
            out,
            release["env"].get(key) == ci["env"].get(key),
            f"release.yml env {key} differs from ci.yml",
        )
    return out


def release_lanes(repo: Repo) -> list[str]:
    """Each release lane still makes the claim its G7H clause names (wheelhouse
    build, built-wheel installs, no skips, lanes a/b/d, the release gate)."""
    out: list[str] = []
    r = repo.workflow("release.yml")

    wheelhouse = job(r, "wheelhouse")
    for command in (
        "pnpm --dir agent install --frozen-lockfile",
        "pnpm --dir agent run bundle",
        "scripts/stage_sidecar.py",
        "uv build --all-packages",
    ):
        _require(out, command in script(wheelhouse), f"wheelhouse no longer runs `{command}`")
    _require(
        out,
        any(u.startswith("actions/upload-artifact") for u in uses(wheelhouse)),
        "wheelhouse uploads no artifact",
    )

    for lane in LANES:
        j = job(r, lane)
        body = script(j)
        needs = j.get("needs", [])
        _require(
            out, needs == "wheelhouse" or "wheelhouse" in needs, f"{lane} does not need wheelhouse"
        )
        _require(
            out,
            any(u.startswith("actions/download-artifact") for u in uses(j)),
            f"{lane} does not download the wheelhouse artifact",
        )
        _require(out, "pipx install" in body, f"{lane} does not pipx-install the wheel")
        _require(
            out,
            "dist/hephaestus_cad-" in body,
            f"{lane} installs something other than the built wheel",
        )
        _require(out, "pip install -e" not in body, f"{lane} installs the source tree")
        _require(
            out, "--unsafe-local-executor" not in body, f"{lane} reaches for the unsafe executor"
        )
        _require(out, not j.get("continue-on-error"), f"{lane} has continue-on-error")
        for step in steps(j):
            label = f"{lane} step {step.get('name')!r}"
            _require(out, not step.get("continue-on-error"), f"{label} has continue-on-error")
            condition = str(step.get("if", ""))
            _require(out, condition in ("", "always()"), f"{label} is conditional on {condition!r}")

    # lane (a): python only, every packaging OS, no Node, no script execution
    a = job(r, "lane-a")
    body = script(a)
    _require(
        out,
        set(a["strategy"]["matrix"]["os"]) >= {"ubuntu-latest", "macos-latest"},
        "lane-a must run on ubuntu-latest and macos-latest",
    )
    _require(out, not any("setup-node" in u for u in uses(a)), "lane-a installed Node")
    _require(
        out,
        ("contains node" in body or "dropping" in body)
        and 'command -v "$binary"' in body
        and "lane (a) is invalid" in body,
        "lane-a no longer removes Node from PATH and asserts it is gone",
    )
    for needle in (
        "heph --version",
        "import hephaestus.core",
        "heph lint",
        "generate_json_schemas",
    ):
        _require(out, needle in body, f"lane-a no longer runs `{needle}`")
    _require(out, "heph build" not in body, "lane-a executed a part script")
    _require(out, ".heph" in body, "lane-a never checks that no store was created")

    for lane in ("lane-a", "lane-b"):
        body = script(job(r, lane))
        _require(
            out,
            "thread-phase" in body and "hostile" in body and "hostile-invoked" in body,
            f"{lane} no longer plants a hostile global pi/thread-phase with a witness file",
        )

    # lane (b): the supported secure Linux lane
    b = job(r, "lane-b")
    body = script(b)
    _require(out, "bubblewrap" in body, "lane-b no longer installs bubblewrap")
    _require(
        out,
        "kernel.apparmor_restrict_unprivileged_userns=0" in body,
        "lane-b no longer unrestricts unprivileged userns",
    )
    node = [s for s in steps(b) if "setup-node" in str(s.get("uses", ""))]
    _require(
        out,
        bool(node) and (node[0].get("with") or {}).get("node-version") == "${{ env.NODE_VERSION }}",
        "lane-b must set up Node at ${{ env.NODE_VERSION }}",
    )
    _require(out, "heph build" in body and "heph check" in body, "lane-b lost build/check")
    _require(out, "tests/release" in body, "lane-b no longer runs the tests/release wheel suite")
    for line in body.splitlines():
        if "pytest" in line and "tests/release" in line:
            _require(
                out,
                "-m " in line and "not slow" not in line,
                "a release step inherits the `not slow` default and skips the wheel "
                f"lanes: {line.strip()}",
            )
    _require(out, "tests/mcp" in body, "lane-b lost the MCP smoke")
    for suite in (
        "core/tests/test_sandbox_base.py",
        "core/tests/test_sandbox_bwrap.py",
        "core/tests/test_sandbox_probe.py",
        "core/tests/test_registry_sandbox.py",
    ):
        _require(out, suite in body, f"the lane-b escape suite lost {suite}")
    _require(
        out,
        any("HEPHAESTUS_WHEELHOUSE" in (s.get("env") or {}) for s in steps(b)),
        "lane-b does not point the wheel suites at the built artifact (HEPHAESTUS_WHEELHOUSE)",
    )

    # lane (d): fail-closed
    body = script(job(r, "lane-d"))
    _require(out, "install -y -q bubblewrap" not in body, "lane-d installs bubblewrap")
    _require(out, "command -v bwrap" in body, "lane-d does not verify bwrap is absent")
    for needle in (
        "sandbox_unavailable",
        "tests/release/test_lane_fail_closed.py",
        "heph build",
        "heph --version",
        "heph lint",
    ):
        _require(out, needle in body, f"lane-d no longer contains `{needle}`")

    # the aggregation
    gate = job(r, "release-gate")
    _require(
        out,
        set(gate.get("needs", [])) == {"wheelhouse", "lane-a", "lane-b", "lane-d", "prior-gates"},
        "release-gate must need exactly wheelhouse, lanes a/b/d and prior-gates; "
        f"got {gate.get('needs')}",
    )
    body = script(gate)
    for needle in (
        "scripts/docs_check.py",
        "license_headers.py --check",
        "heph bench leaderboard --check",
    ):
        _require(out, needle in body, f"release-gate no longer runs `{needle}`")
    tag = [s for s in steps(gate) if "tag" in str(s.get("name", ""))]
    _require(out, bool(tag), "nothing in release-gate checks the tag against the built version")
    if tag:
        _require(
            out,
            tag[0].get("if") == "startsWith(github.ref, 'refs/tags/')",
            "release-gate's tag step must run only on tag refs",
        )
        _require(
            out,
            "does not match built version" in str(tag[0].get("run")),
            "release-gate's tag step no longer compares tag and built version",
        )
    return out


def lane_c_deferral(repo: Repo) -> list[str]:
    """Lane (c) stays DEFERRED (2026-08-13 G7H amendment): no lane-c job, the
    dated record in release.yml, mission_plan.md and CI_ONLY.md, the record
    preserving what the lane proved, and lane (d)'s amended macOS clause."""
    out: list[str] = []
    _require(
        out,
        "lane-c" not in repo.workflow("release.yml")["jobs"],
        "a lane-c job reappeared in release.yml; revisit the 2026-08-13 deferral first",
    )
    text = repo.text(".github/workflows/release.yml")
    _require(
        out,
        "DEFERRED" in text and "2026-08-13" in text and "OCI backend" in text,
        "release.yml no longer carries the dated lane (c) deferral record",
    )
    for fact in (
        "macOS",
        "DETECTED",
        "capability probe",
        "read-only root",
        "no network",
        "escape suite",
        "Stage 7",
    ):
        _require(out, fact in text, f"the release.yml lane (c) deferral record lost {fact!r}")
    _require(
        out,
        "on macOS the product refuses script execution" in text and "by design in v0.1" in text,
        "release.yml lost lane (d)'s amended macOS clause",
    )
    plan = repo.text("mission_plan.md")
    _require(
        out, "G7H amendment (2026-08-13" in plan, "mission_plan.md lost the dated G7H amendment"
    )
    _require(out, "DEFERRED to the post-v0.1" in plan, "mission_plan.md lost the lane (c) deferral")
    _require(
        out,
        "DEFERRED (2026-08-13" in repo.text(CI_ONLY),
        "CI_ONLY.md §3 no longer records the lane (c) deferral",
    )
    return out


def ci_check_names(repo: Repo) -> set[str]:
    """Every check name ci.yml publishes, with its ``shard`` matrix expanded."""
    names: set[str] = set()
    for job_id, job_def in repo.workflow("ci.yml")["jobs"].items():
        template = str(job_def.get("name", job_id))
        shards = ((job_def.get("strategy") or {}).get("matrix") or {}).get("shard")
        if shards:
            names.update(template.replace("${{ matrix.shard }}", str(s)).strip() for s in shards)
        else:
            names.add(template.strip())
    return names


def release_prior_gates(repo: Repo) -> list[str]:
    """release.yml's prior-gates ``required=(...)`` list equals the set of check
    names ci.yml publishes — a new CI job cannot escape the release gate and a
    renamed one fails loudly."""
    body = script(job(repo.workflow("release.yml"), "prior-gates"))
    required = {
        m.group(1)
        for m in (re.match(r'^\s*"([^"]+)"\s*(#.*)?$', line) for line in body.splitlines())
        if m is not None
    }
    published = ci_check_names(repo)
    out: list[str] = []
    if published - required:
        out.append(
            "ci.yml publishes checks release.yml's prior-gates does not require: "
            f"{sorted(published - required)}"
        )
    if required - published:
        out.append(
            "release.yml's prior-gates requires checks ci.yml does not publish: "
            f"{sorted(required - published)}"
        )
    return out


def bench_workflow(repo: Repo) -> list[str]:
    """bench.yml runs on dispatch + a weekly schedule, publishes the leaderboard
    artifact without credentials, never writes the archive, and runs the paid
    corpus job only on opt-in with a sidecar and the secure executor."""
    out: list[str] = []
    bench = repo.workflow("bench.yml")
    text = repo.text(".github/workflows/bench.yml")
    triggers = bench[ON]
    _require(out, "workflow_dispatch" in triggers, "bench.yml lost workflow_dispatch")
    crons = [e["cron"] for e in triggers.get("schedule") or []]
    _require(
        out,
        bool(crons) and all(len(c.split()) == 5 and c.split()[4] != "*" for c in crons),
        f"bench.yml must run on a weekly schedule (got {crons})",
    )
    board = job(bench, "leaderboard")
    uploads = [
        s for s in steps(board) if str(s.get("uses", "")).startswith("actions/upload-artifact")
    ]
    _require(
        out,
        bool(uploads)
        and (uploads[0].get("with") or {}).get("name") == "leaderboard"
        and (uploads[0].get("with") or {}).get("if-no-files-found") == "error",
        "bench.yml leaderboard must upload artifact `leaderboard` with if-no-files-found: error",
    )
    _require(out, "secrets." not in json.dumps(board), "the leaderboard job reads a secret")
    _require(
        out,
        "heph bench leaderboard --check" in script(board),
        "the leaderboard job no longer checks the committed page",
    )
    _require(
        out,
        "git commit" not in text and "git push" not in text,
        "bench.yml commits or pushes",
    )
    _require(out, "--results-dir" in text, "bench.yml no longer passes --results-dir")
    corpus = job(bench, "corpus")
    body = script(corpus)
    _require(out, "$RUNNER_TEMP/results" in body, "the corpus job writes into bench/results/")
    condition = str(corpus.get("if", ""))
    for needle in ("workflow_dispatch", "inputs.run_corpus", "inputs.model"):
        _require(out, needle in condition, f"the corpus job's `if:` no longer requires {needle}")
    for needle in ("pnpm --dir agent run bundle", "scripts/stage_sidecar.py", "bubblewrap"):
        _require(out, needle in body, f"the corpus job no longer runs `{needle}`")
    return out


# ==========================================================================
# rules: tests/release/CI_ONLY.md

CI_ONLY = "tests/release/CI_ONLY.md"
_ROW_RE = re.compile(r"`(\w+\.yml)`\s*→\s*`([\w-]+)`([^|\n]*)")
_STEP_RE = re.compile(r"\*([^*]+)\*")
#: Where CI_ONLY.md's named pinning checks may live.
_PIN_HOMES = ("tests/release/test_*.py", "scripts/lint_repo.py")


def ci_only_map(repo: Repo) -> list[str]:
    """CI_ONLY.md's citations resolve to real workflow jobs and steps, every lane
    is accounted for, its named pins exist, the G6 KNOWN RED paragraph tracks
    mission_plan.md, and no tests/release test skips with a CI-only reason."""
    out: list[str] = []
    doc = repo.text(CI_ONLY)
    citations = [
        (wf, jb, [s.strip() for s in _STEP_RE.findall(tail)])
        for wf, jb, tail in _ROW_RE.findall(doc)
    ]
    if len(citations) < 10 or not any(s for _, _, s in citations):
        out.append(f"only {len(citations)} citations parsed from CI_ONLY.md; the format changed")
    for wf in ("release.yml", "bench.yml"):
        _require(out, repo.exists(f".github/workflows/{wf}"), f"CI_ONLY.md cites missing {wf}")
    for wf, jb, cited in citations:
        definition = repo.workflow(wf)["jobs"].get(jb)
        if definition is None:
            out.append(f"{wf} has no job `{jb}` (CI_ONLY.md cites it)")
            continue
        names = {str(s.get("name", "")).strip() for s in steps(definition)}
        out += [
            f"{wf}:{jb} has no step named '{s}' (CI_ONLY.md cites it)"
            for s in cited
            if s not in names
        ]
    for jb in ("lane-a", "lane-b", "lane-c", "lane-d", "prior-gates", "release-gate"):
        _require(out, f"`{jb}`" in doc, f"CI_ONLY.md never mentions `{jb}`")

    # The deferred lane names the checks that pin it, and they exist.
    _require(out, "DEFERRED (2026-08-13" in doc, "CI_ONLY.md lost the dated lane (c) deferral")
    homes = [p for pattern in _PIN_HOMES for p in sorted(repo.root.glob(pattern))]
    for pin in ("lane_c_deferral", "test_secure_backend_platform_policy_stays_fail_closed"):
        if pin not in doc:
            out.append(f"CI_ONLY.md does not name the pinning check {pin}")
        elif not any(f"def {pin}(" in p.read_text(encoding="utf-8") for p in homes):
            out.append(f"CI_ONLY.md names {pin}, but nothing in {_PIN_HOMES} defines it")

    # G6's bench clause: KNOWN RED exactly while mission_plan.md records it OPEN.
    plan = repo.text("mission_plan.md")
    section = plan.split("**G6 status", 1)
    if len(section) != 2:
        out.append("mission_plan.md no longer has a `**G6 status` section")
    else:
        open_in_plan = "OPEN" in section[1].split("\n## ", 1)[0]
        marked_red = "KNOWN RED (G6's bench clause)" in doc
        if open_in_plan and not marked_red:
            out.append(
                "mission_plan.md records G6's bench clause OPEN; "
                "CI_ONLY.md §5 must mark it KNOWN RED"
            )
        if marked_red and not open_in_plan:
            out.append(
                "G6's bench clause is no longer OPEN; delete CI_ONLY.md §5's KNOWN RED paragraph"
            )
        if marked_red:
            summary = "bench/results/gpt-5.6-sol/2026-07-29.json"
            if not repo.exists(summary):
                out.append(f"CI_ONLY.md's KNOWN RED cites {summary}, which does not exist")
            else:
                data = json.loads(repo.text(summary))
                if data["meets_gate"] is not False or data["pass_rate_prose"] >= 0.70:
                    out.append(f"{summary} no longer corroborates CI_ONLY.md's KNOWN RED entry")

    # No CI-only clause is also claimed as a local skip.
    for path in sorted((repo.root / "tests" / "release").glob("test_*.py")):
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            stripped = line.strip()
            if stripped.startswith(("pytest.skip", "@pytest.mark.skip")) and re.search(
                r"lane \((a|c|d)\)|prior-gates|release-gate", stripped
            ):
                out.append(f"CI-only clause skipped locally: {path.name}:{lineno}: {stripped}")
    return out


# ==========================================================================
# the rule list and the CLI


class Rule(NamedTuple):
    id: str
    check: Callable[[Repo], list[str]]

    @property
    def summary(self) -> str:
        doc = self.check.__doc__ or ""
        return " ".join(doc.split())


RULES: tuple[Rule, ...] = (
    Rule("test-dirs-collected", test_dirs_collected),
    Rule("test-dirs-gated", test_dirs_gated),
    Rule("pinned-image-marker", pinned_image_marker),
    Rule("hypothesis-deadline", hypothesis_deadline),
    Rule("lint-steps-no-paths", lint_steps_take_no_paths),
    Rule("ruff-exclusions-justified", ruff_exclusions_justified),
    Rule("pnpm-pin", pnpm_pin_agrees),
    Rule("comment-references", governing_comment_references),
    Rule("bootstrap-lanes", bootstrap_lanes),
    Rule("require-env", require_env_on_provisioned_jobs),
    Rule("sidecar-digest", sidecar_digest_recorded),
    Rule("stage11-lane", stage11_lane),
    Rule("doc-tests-list", doc_tests_list),
    Rule("workflow-safety", workflow_safety),
    Rule("valid-shell", run_blocks_valid_shell),
    Rule("release-shape", release_workflow_shape),
    Rule("release-lanes", release_lanes),
    Rule("lane-c-deferral", lane_c_deferral),
    Rule("prior-gates", release_prior_gates),
    Rule("bench-workflow", bench_workflow),
    Rule("ci-only-map", ci_only_map),
)


def run(root: Path, only: list[str] | None = None) -> dict[str, list[str]]:
    """``{rule id: [violation, ...]}`` for the selected rules (all by default)."""
    known = {r.id for r in RULES}
    unknown = sorted(set(only or []) - known)
    if unknown:
        raise ValueError(f"unknown rule(s) {unknown}; known: {sorted(known)}")
    repo = Repo(root)
    results: dict[str, list[str]] = {}
    for rule in RULES:
        if only and rule.id not in only:
            continue
        try:
            results[rule.id] = rule.check(repo)
        except (KeyError, IndexError, TypeError, ValueError, AttributeError, OSError) as exc:
            results[rule.id] = [f"could not evaluate ({type(exc).__name__}: {exc})"]
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="checkout to lint")
    parser.add_argument("--rule", action="append", default=[], help="run only this rule id")
    parser.add_argument("--list", action="store_true", help="print the rule list and exit")
    args = parser.parse_args(argv)

    if args.list:
        width = max(len(r.id) for r in RULES)
        for rule in RULES:
            print(f"{rule.id:<{width}}  {rule.summary}")
        return 0
    try:
        results = run(args.root.resolve(), args.rule or None)
    except ValueError as exc:
        print(f"lint_repo: {exc}", file=sys.stderr)
        return 2
    failed = 0
    for rule_id, violations in results.items():
        for violation in violations:
            print(f"[{rule_id}] {violation}", file=sys.stderr)
        failed += bool(violations)
    if failed:
        print(
            f"lint_repo: {failed} of {len(results)} rule(s) failed "
            "(run with --list for what each rule enforces)",
            file=sys.stderr,
        )
        return 1
    print(f"lint_repo: {len(results)} rule(s) passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())

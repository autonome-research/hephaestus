# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0

"""``scripts/lint_repo.py`` would catch what it exists to catch.

The linter's rules run against the real checkout in the ``docs`` CI job; this
module does not repeat that. It proves each rule is *sensitive*: every rule
passes on a known-good input and fires, with its own message, on a minimally
broken copy of it. A rule that silently stopped matching anything would pass
the CI job forever, so the sensitivity half is the one worth a test.

Workflow and document rules are exercised on a copy of the real files with one
edit applied (so the input is realistic and the positive control is the real
configuration); the test-tree census rules on small synthetic trees.
"""

from __future__ import annotations

import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

import lint_repo  # noqa: E402

CI = ".github/workflows/ci.yml"
RELEASE = ".github/workflows/release.yml"
BENCH = ".github/workflows/bench.yml"

#: The real files the workflow/document rules read.
_COPIED = (
    CI,
    RELEASE,
    BENCH,
    ".github/workflows/ci-image.yml",
    "pyproject.toml",
    "mission_plan.md",
    "tests/stage7h/CI_ONLY.md",
    "tests/stage7h/test_lane_fail_closed.py",
    "scripts/lint_repo.py",
    "docker/ci/README.md",
    "agent/package.json",
    "web/package.json",
)


def _doc_test_files() -> list[str]:
    """What the `doc tests` job names, so `doc-tests-list` passes on the copy."""
    return [
        path
        for step in lint_repo.pytest_steps(lint_repo.Repo(REPO))
        if step.job == "doc tests"
        for path in lint_repo.pytest_paths(step.command)
    ]


def _copy_real(root: Path) -> Path:
    for relative in (*_COPIED, *_doc_test_files()):
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / relative, target)
    return root


def _violations(root: Path, rule: str) -> list[str]:
    return lint_repo.run(root, [rule])[rule]


def _replace(old: str, new: str, count: int = 1) -> Callable[[str], str]:
    def edit(text: str) -> str:
        assert old in text, f"fixture edit target {old!r} is gone; update this test"
        return text.replace(old, new, count)

    return edit


def _yaml_edit(change: Callable[[dict[str, Any]], None]) -> Callable[[str], str]:
    """Edit the parsed workflow (comments are lost; only for rules that read jobs)."""

    def edit(text: str) -> str:
        doc = yaml.safe_load(text)
        change(doc)
        return yaml.safe_dump(doc, sort_keys=False)

    return edit


def _drop_env(job: str, key: str) -> Callable[[str], str]:
    return _yaml_edit(lambda d: d["jobs"][job]["env"].pop(key))


def _add_step(job: str, step: dict[str, Any]) -> Callable[[str], str]:
    return _yaml_edit(lambda d: d["jobs"][job]["steps"].append(step))


#: (rule, file to edit, edit, substring the violation must contain)
CASES: list[tuple[str, str, Callable[[str], str], str]] = [
    (
        "prior-gates",
        RELEASE,
        _replace('"contract" ', '"contrakt" '),
        "does not require: ['contract']",
    ),
    ("prior-gates", CI, _replace("name: contract\n", "name: contract v2\n"), "contract v2"),
    (
        "release-lanes",
        RELEASE,
        _replace("uv build --all-packages", "uv build"),
        "uv build --all-packages",
    ),
    (
        "release-lanes",
        RELEASE,
        _yaml_edit(lambda d: d["jobs"]["lane-d"].update({"continue-on-error": True})),
        "lane-d has continue-on-error",
    ),
    ("lane-c-deferral", RELEASE, _replace("DETECTED", "detected"), "lost 'DETECTED'"),
    (
        "lane-c-deferral",
        RELEASE,
        _yaml_edit(lambda d: d["jobs"].update({"lane-c": {"runs-on": "macos-latest"}})),
        "lane-c job reappeared",
    ),
    (
        "release-shape",
        RELEASE,
        _replace("  contents: read\n", "  contents: write\n"),
        "permissions",
    ),
    (
        "bench-workflow",
        BENCH,
        _replace("if-no-files-found: error", "if-no-files-found: warn"),
        "if-no-files-found",
    ),
    (
        "workflow-safety",
        CI,
        _replace("actions/checkout@v4", "actions/checkout@v3"),
        "different versions",
    ),
    (
        "workflow-safety",
        CI,
        _replace("  pull_request:\n", "  pull_request_target:\n"),
        "pull_request_target",
    ),
    (
        "valid-shell",
        CI,
        _replace("run: uv run pytest contract/tests -q", "run: uv run pytest contract/tests -q )"),
        "not valid shell",
    ),
    ("require-env", CI, _drop_env("core", "HEPHAESTUS_REQUIRE_BWRAP"), "core: installs bubblewrap"),
    (
        "require-env",
        CI,
        _drop_env("stage7h", "HEPHAESTUS_REQUIRE_SIDECAR"),
        "stage7h: installs Node",
    ),
    (
        "bootstrap-lanes",
        CI,
        _drop_env("bootstrap", "HEPHAESTUS_REQUIRE_SIDECAR"),
        "HEPHAESTUS_REQUIRE_SIDECAR=1",
    ),
    (
        "bootstrap-lanes",
        CI,
        _add_step("bootstrap", {"uses": "astral-sh/setup-uv@v5"}),
        "pre-installs uv",
    ),
    (
        "sidecar-digest",
        RELEASE,
        _replace("uv run python -m hephaestus.testing.sidecar", "true"),
        "HEPHAESTUS_SKIP_SIDECAR_BUILD=1 with no earlier",
    ),
    ("stage11-lane", CI, _add_step("stages11", {"uses": "actions/setup-node@v4"}), "installs Node"),
    (
        "lint-steps-no-paths",
        CI,
        _replace("- run: uv run pyright\n", "- run: uv run pyright core\n"),
        "narrows the target",
    ),
    ("pnpm-pin", BENCH, _replace('PNPM_VERSION: "', 'PNPM_VERSION: "9.'), "these disagree"),
    (
        "ruff-exclusions-justified",
        "pyproject.toml",
        _replace('    "corpus",\n', '    "corpus",\n    "zzz_unexplained",\n'),
        "zzz_unexplained",
    ),
    (
        "doc-tests-list",
        CI,
        _replace("tests/stage7h/test_docs_set.py", "tests/stage7h/test_gone.py"),
        "test_gone.py",
    ),
    (
        "ci-only-map",
        "tests/stage7h/CI_ONLY.md",
        _replace("*pipx install the built wheel*", "*a step nobody wrote*"),
        "no step named 'a step nobody wrote'",
    ),
    (
        "ci-only-map",
        "tests/stage7h/CI_ONLY.md",
        _replace("lane_c_deferral", "lane_c_deferal", count=-1),
        "does not name the pinning check lane_c_deferral",
    ),
]


@pytest.mark.parametrize(
    ("rule", "relative", "edit", "expected"),
    CASES,
    ids=[f"{c[0]}-{i}" for i, c in enumerate(CASES)],
)
def test_each_workflow_rule_passes_on_the_real_files_and_fires_on_a_broken_copy(
    tmp_path: Path, rule: str, relative: str, edit: Callable[[str], str], expected: str
) -> None:
    root = _copy_real(tmp_path)
    assert _violations(root, rule) == [], f"{rule} fails on the unedited copy"
    target = root / relative
    target.write_text(edit(target.read_text(encoding="utf-8")), encoding="utf-8")
    found = _violations(root, rule)
    assert any(expected in v for v in found), f"{rule} did not report {expected!r}: {found}"


# --------------------------------------------------------------------------
# the census rules, on synthetic trees


def _tree(root: Path, files: dict[str, str]) -> Path:
    for relative, text in files.items():
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text(text, encoding="utf-8")
    return root


_PYPROJECT = """
[tool.pytest.ini_options]
testpaths = ["a/tests", "c/tests"]
addopts = '-ra -m "not slow and not pinned_image"'
markers = ["slow: x", "pinned_image: y"]
"""


def _ci(*commands: tuple[str, str]) -> str:
    jobs = {
        f"j{i}": {"name": name, "steps": [{"run": command}]}
        for i, (name, command) in enumerate(commands)
    }
    return yaml.safe_dump({"name": "ci", "jobs": jobs})


_MARKED = "import pytest\n\npytestmark = pytest.mark.pinned_image\n"
_GOLDEN_LANE = ("render goldens (pinned image)", "uv run pytest a/tests -m pinned_image -q")


def test_test_dirs_collected_fires_on_an_uncollected_directory(tmp_path: Path) -> None:
    files = {"pyproject.toml": _PYPROJECT, "a/tests/test_x.py": "", "c/tests/test_z.py": ""}
    assert _violations(_tree(tmp_path, files), "test-dirs-collected") == []
    _tree(tmp_path, {"b/tests/test_y.py": ""})
    assert any("b/tests" in v for v in _violations(tmp_path, "test-dirs-collected"))


def test_test_dirs_gated_fires_on_a_directory_no_job_names(tmp_path: Path) -> None:
    files = {
        "pyproject.toml": _PYPROJECT,
        CI: _ci(("a", "uv run pytest a/tests -q"), ("c", "uv run pytest c/tests/test_z.py -q")),
        "a/tests/test_x.py": "",
        "c/tests/test_z.py": "",
    }
    assert _violations(_tree(tmp_path, files), "test-dirs-gated") == []
    _tree(tmp_path, {CI: _ci(("a", "uv run pytest a/tests -q"))})
    assert any("c/tests" in v for v in _violations(tmp_path, "test-dirs-gated"))


@pytest.mark.parametrize(
    ("lanes", "expected"),
    [
        ([("a", "uv run pytest a/tests -q")], "run in no pinned-image lane"),
        ([_GOLDEN_LANE, ("a", 'uv run pytest a/tests -m "not slow" -q')], "does not deselect"),
        ([_GOLDEN_LANE, ("a", "uv run pytest a/tests --ignore=a/tests/test_g.py")], "by path"),
    ],
)
def test_pinned_image_marker_fires_on_each_direction(
    tmp_path: Path, lanes: list[tuple[str, str]], expected: str
) -> None:
    files = {"pyproject.toml": _PYPROJECT, CI: _ci(_GOLDEN_LANE), "a/tests/test_g.py": _MARKED}
    assert _violations(_tree(tmp_path, files), "pinned-image-marker") == []
    _tree(tmp_path, {CI: _ci(*lanes)})
    assert any(expected in v for v in _violations(tmp_path, "pinned-image-marker"))


def test_pinned_image_marker_fires_when_the_default_stops_deselecting(tmp_path: Path) -> None:
    pyproject = _PYPROJECT.replace(" and not pinned_image", "")
    files = {"pyproject.toml": pyproject, CI: _ci(_GOLDEN_LANE), "a/tests/test_g.py": _MARKED}
    found = _violations(_tree(tmp_path, files), "pinned-image-marker")
    assert any("no longer deselects pinned_image" in v for v in found)


def test_hypothesis_deadline_fires_on_a_new_offender_and_on_stale_debt(tmp_path: Path) -> None:
    debt = next(iter(lint_repo.SETTINGS_DEBT))
    files = {debt: "@settings(max_examples=5)\n", "a/tests/test_p.py": "@settings(deadline=None)\n"}
    assert _violations(_tree(tmp_path, files), "hypothesis-deadline") == []
    _tree(tmp_path, {"a/tests/test_p.py": "@settings(max_examples=5)\n"})
    assert any("a/tests/test_p.py" in v for v in _violations(tmp_path, "hypothesis-deadline"))
    _tree(tmp_path, {debt: "@settings(deadline=None)\n", "a/tests/test_p.py": ""})
    assert any("no longer omits" in v for v in _violations(tmp_path, "hypothesis-deadline"))


def test_comment_references_fires_on_a_dead_enforcer_name(tmp_path: Path) -> None:
    files = {
        "pyproject.toml": "# scripts/lint_repo.py::release_prior_gates holds this\n",
        "opstore/pyproject.toml": "",
        CI: "name: ci\n",
        RELEASE: "name: release\n",
        BENCH: "name: bench\n",
        "CONTRIBUTING.md": "See `scripts/lint_repo.py`.\n",
    }
    _tree(tmp_path, files)
    _tree(
        tmp_path, {"scripts/lint_repo.py": (REPO / "scripts" / "lint_repo.py").read_text("utf-8")}
    )
    assert _violations(tmp_path, "comment-references") == []
    _tree(tmp_path, {CI: "# tests/stage7h/test_gone.py::test_x pins this\nname: ci\n"})
    _tree(tmp_path, {"pyproject.toml": "# scripts/lint_repo.py::no_such_rule\n"})
    found = _violations(tmp_path, "comment-references")
    assert any("test_gone.py does not exist" in v for v in found), found
    assert any("has no no_such_rule" in v for v in found), found


# --------------------------------------------------------------------------
# the harness


def test_every_rule_has_a_sensitivity_test() -> None:
    """A rule added without a case here could be vacuous and nobody would know."""
    tested = {case[0] for case in CASES} | {
        "test-dirs-collected",
        "test-dirs-gated",
        "pinned-image-marker",
        "hypothesis-deadline",
        "comment-references",
    }
    assert {rule.id for rule in lint_repo.RULES} == tested


def test_the_skip_build_variable_matches_the_helper() -> None:
    import hephaestus.testing.sidecar as sidecar_mod

    assert lint_repo.SKIP_BUILD_ENV == sidecar_mod.SKIP_BUILD_ENV


def test_the_cli_exits_non_zero_on_a_violation_and_on_an_unknown_rule(tmp_path: Path) -> None:
    root = _copy_real(tmp_path)
    assert lint_repo.main(["--root", str(root), "--rule", "prior-gates"]) == 0
    (root / RELEASE).write_text(
        _replace('"contract" ', '"contrakt" ')((root / RELEASE).read_text(encoding="utf-8")),
        encoding="utf-8",
    )
    assert lint_repo.main(["--root", str(root), "--rule", "prior-gates"]) == 1
    assert lint_repo.main(["--root", str(root), "--rule", "no-such-rule"]) == 2
    assert lint_repo.main(["--list"]) == 0


def test_a_rule_that_cannot_evaluate_is_a_violation_not_a_crash(tmp_path: Path) -> None:
    root = _copy_real(tmp_path)
    (root / RELEASE).write_text(
        _yaml_edit(lambda d: d["jobs"].pop("prior-gates"))((root / RELEASE).read_text("utf-8")),
        encoding="utf-8",
    )
    found = _violations(root, "prior-gates")
    assert len(found) == 1 and "could not evaluate" in found[0] and "prior-gates" in found[0]

# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0

"""The repository Hypothesis profile is loaded, effective, and cheap.

J-mirrors-and-dx-13: six ``@settings`` blocks ran under the per-example
wall-clock deadline, which measures the runner rather than the property.

Two mechanisms, and the ORDER matters. The authority is the repository profile
in `hephaestus.testing.hypothesis_profile`, loaded as a pytest `-p` plugin from
`[tool.pytest.ini_options] addopts`, which sets `deadline=None` for every
property in the tree — including the ones nobody has written yet. This module
proves that profile is loaded, effective, and costs nothing at startup. The
second line is the per-site ``@settings(deadline=...)`` census, which keeps
holding if somebody overrides the ini's addopts (`-o addopts=...`); it is a
structural check and lives in ``scripts/lint_repo.py`` (rule
``hypothesis-deadline``).

The rest of this file's former census also moved there, where the ``docs`` CI
job runs it on every change: every test directory is collected and named by a
CI job (J-mirrors-and-dx-22, -30: rules ``test-dirs-collected`` and
``test-dirs-gated``) and the ``pinned_image`` marker in both directions
(J-mirrors-and-dx-18: rule ``pinned-image-marker``). J-mirrors-and-dx-21 (one
free-port helper, and it retries) is covered by ``test_free_port_helper.py``.
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def test_the_repository_hypothesis_profile_is_the_loaded_one() -> None:
    """Registered is not loaded, and loaded is not effective.

    Asserted three ways, because the two cheap ways can both pass while the
    property is still on a 200 ms clock: the plugin is imported at startup, the
    resolved default carries no deadline, and — the only one that cannot be
    faked — a property whose single example sleeps past the stock deadline
    actually passes. Reproduce the pre-fix red with
    ``uv run pytest <this file> -o addopts=-ra``.
    """
    # Read sys.modules BEFORE the import below: importing the module registers
    # AND loads the profile as a side effect, so asking afterwards would answer
    # "yes" in a session that never loaded the plugin. Verified by running this
    # file with `-o addopts=-ra`, which must red on exactly this line.
    loaded_at_startup = "hephaestus.testing.hypothesis_profile" in sys.modules

    from hephaestus.testing.hypothesis_profile import PROFILE
    from hypothesis import given, settings
    from hypothesis import strategies as st

    assert loaded_at_startup, (
        "the repository Hypothesis profile is not loaded: `[tool.pytest.ini_options] "
        "addopts` must carry `-p hephaestus.testing.hypothesis_profile`"
    )
    assert settings.default.deadline is None, (
        f"profile {PROFILE!r} registered but did not load: the resolved Hypothesis "
        f"default still carries a wall-clock deadline ({settings.default.deadline!r})"
    )

    @settings(max_examples=1)
    @given(st.just(0))
    def sleeps_past_the_stock_deadline(_: int) -> None:
        time.sleep(0.25)  # the stock deadline is 200 ms per example

    sleeps_past_the_stock_deadline()


def test_the_hypothesis_plugin_costs_nothing_at_startup() -> None:
    """Why :mod:`hephaestus.testing`'s re-exports are lazy (PEP 562).

    A ``-p`` plugin is imported before collection, so an eager package body
    would charge EVERY pytest session in the repository for the CAD kernel —
    measured at ~4.4 s, including ``contract/tests``, a ~3.5 s lane with no
    ``hephaestus.testing`` consumer in it. Asked in a subprocess because this
    session has long since imported the kernel for other reasons.
    """
    probe = (
        "import sys, hephaestus.testing.hypothesis_profile as p; "
        "print(p.PROFILE); "
        "print(sorted(m for m in sys.modules if m.startswith('hephaestus.core')))"
    )
    done = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        cwd=REPO,
        check=True,
    )
    profile, kernel = done.stdout.splitlines()[:2]
    assert profile == "hephaestus"
    assert kernel == "[]", (
        "importing the Hypothesis plugin now pulls the CAD kernel at pytest "
        f"startup: {kernel}. Keep `hephaestus.testing`'s re-exports lazy."
    )

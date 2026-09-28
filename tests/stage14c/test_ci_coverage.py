"""Mission rule 1: all shipped CAM suites must have actual CI commands."""

from pathlib import Path


def test_ci_runs_all_three_cam_suites_and_release_requires_the_lane() -> None:
    root = Path(__file__).resolve().parents[2]
    ci = (root / ".github/workflows/ci.yml").read_text()
    lane = ci.split("  stages14:\n", 1)[1].split("  stage12-measurements:", 1)[0]
    assert "name: stage gates 14A-14C" in lane
    assert "uv run pytest tests/stage14a tests/stage14b tests/stage14c -q" in lane
    assert "bubblewrap" in lane
    assert "libegl1" in lane
    release = (root / ".github/workflows/release.yml").read_text()
    assert '"stage gates 14A-14C"' in release
    pinned = ci.split("  stage14-pinned:\n", 1)[1].split("  stage12-measurements:", 1)[0]
    assert "image: ghcr.io/autonome-research/hephaestus-ci@sha256:" in pinned
    assert "HEPHAESTUS_CI_IMAGE_DIGEST" in pinned
    assert "uv sync --dev --frozen" in pinned
    for module in (
        "test_bounded.py",
        "test_collision.py",
        "test_perf.py",
        "test_pinned_evidence.py",
    ):
        assert f"tests/stage14c/{module}" in pinned
    assert "test_pinned_evidence.py -m pinned_image" in pinned
    assert '"stage14 verification (pinned image)"' in release

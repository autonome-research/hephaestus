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

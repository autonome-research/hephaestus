"""No-process closed-wire tests; live native evidence is a separate contained lane."""

import base64
import copy
import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hephaestus.core.executor.sandbox import native_cam_execution as native
from hephaestus.core.executor.sandbox.execution_mvp_protocol import canonical, digest
from hephaestus.core.executor.sandbox.native_cam_input import blob_of, read_regular, validate

FIXTURE = (
    Path(__file__).resolve().parents[2] / "tests/fixtures/synthetic_cam/native-drill-epoch.json"
)


def expected_result(epoch):
    """Independent 3-move drill oracle, not a call to the CAM generator/validator."""
    descriptor = canonical(
        {"epoch_sha256": digest(canonical(epoch)), "dependency_sha256": "c" * 64}
    )
    binding = {
        "job": "a" * 32,
        "protocol": native.PROTOCOL,
        "input_sha256": digest(descriptor),
        "config_sha256": "b" * 64,
        "source_sha256": "d" * 64,
    }
    # RAM-only analytic emitted bytes; exact modal/feed/approach/retract digest.
    program = b"(ref_linear_ij)\nG0 X10 Y10 Z5\nG1 X10 Y10 Z-4 F180\nG0 X10 Y10 Z5\n"
    floor = 10 * 0.25 * (2.5 - math.sqrt(2.5**2 - (0.25 / 2) ** 2)) * 25
    row = {
        "setup": "setup",
        "program_sha256": digest(program),
        "coverage": "covered",
        "coverage_counts": {"covered": 1, "uncovered": 0, "occlusions": 0},
        "coverage_details": {
            "covered": [{"tag": "work:drill_a", "operation": "drill"}],
            "uncovered": [],
            "occlusions": [],
            "topology": [
                {
                    "part": "work",
                    "solids": [[None, None, None, None, None, None, [7.5, 10.0, 4.0, 2.5], None]],
                }
            ],
        },
        "collision_details": [],
        "round_trip": "round_trip_identical",
        "moves": 3,
        "parsed_moves": 3,
        "simulation": {
            "verdict": "matches_at_samples",
            "a_only_mm3": 0.0,
            "b_only_mm3": 0.0,
            "common_mm3": 3600 - math.pi * 2.5**2 * 4,
            "max_deviation_mm": 0.0,
            "samples_evaluated": 37,
            "per_op": [{"op": "drill", "samples": 37, "moves": 3}],
            "min_resolvable_mm3": floor,
            "min_resolvable_inputs": {
                "operation": "drill",
                "step_mm": 0.25,
                "r_mm": 2.5,
                "doc_mm": 25.0,
            },
            "budgets": {
                "gouge_budget_mm3": 1.5,
                "rest_budget_mm3": 3.0,
                "max_deviation_mm": 0.5,
                "rejects_mm3": 1.5,
            },
        },
        "collision": {
            "verdict": "no_collision_at_samples_in_declared_scene",
            "samples_evaluated": 10,
            "subsample": 8,
            "booleans_evaluated": 20,
            "potential_booleans": 20,
            "work_by_operation": [
                {
                    "operation": "drill",
                    "samples_evaluated": 10,
                    "checked_bodies": ["shank", "holder"],
                    "potential_booleans": 20,
                    "booleans_evaluated": 20,
                }
            ],
            "checked_bodies": ["shank", "holder"],
            "scene": ["fixture:fixture:clamp"],
            "in_process_stock_not_modelled": True,
            "not_checked": [
                "in_process_stock_not_modelled",
                "spindle_nose",
                "machine_column",
                "machine_table",
                "enclosure",
                "axis_travel_limits",
                "tool_changer",
                "approach_before_first_declared_endpoint",
            ],
        },
        "collision_events": 0,
        "max_overlap_mm3": 0.0,
        "blocking": False,
    }
    return {
        "binding": binding,
        "result": {
            "epoch_sha256": digest(canonical(epoch)),
            "scope": "native_sampled_evidence_only",
            "setups": [row],
        },
    }, descriptor


class NativeProtocolTests(unittest.TestCase):
    def setUp(self):
        self.epoch = validate(FIXTURE.read_bytes())
        self.result, self.descriptor = expected_result(self.epoch)

    def check(self, result):
        return native.validate_result(
            canonical(result), self.result["binding"], self.descriptor, self.epoch
        )

    def test_full_analytic_summary(self):
        self.assertEqual(self.check(self.result), self.result)
        self.assertEqual(
            self.result["result"]["setups"][0]["program_sha256"],
            "474726d945972bc3844055f6bee1af41b59aa343337346396ca75f5460feb760",
        )

    def test_closed_schema_at_every_summary_level(self):
        for path in (
            [],
            ["result"],
            ["result", "setups", 0],
            ["result", "setups", 0, "coverage_details"],
            ["result", "setups", 0, "coverage_details", "covered", 0],
            ["result", "setups", 0, "coverage_details", "topology", 0],
            ["result", "setups", 0, "simulation"],
            ["result", "setups", 0, "collision"],
            ["result", "setups", 0, "collision", "work_by_operation", 0],
            ["result", "setups", 0, "simulation", "per_op", 0],
        ):
            obj = copy.deepcopy(self.result)
            target = obj
            for key in path:
                target = target[key]
            target["program"] = "G0 X0 Y0 Z5\n"
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.check(obj)

    def test_false_green_counts_bindings_and_scene_refused(self):
        variants = [
            (["result", "epoch_sha256"], "e" * 64),
            (["result", "setups"], []),
            (["result", "setups", 0, "moves"], True),
            (["result", "setups", 0, "coverage_counts", "covered"], 0),
            (["result", "setups", 0, "coverage_counts", "covered"], 2),
            (["result", "setups", 0, "coverage_counts", "covered"], True),
            (["result", "setups", 0, "coverage_details", "covered", 0, "operation"], "other"),
            (["result", "setups", 0, "coverage_details", "topology"], []),
            (["result", "setups", 0, "coverage_details", "occlusions"], [{}]),
            (["result", "setups", 0, "collision_details"], [{}]),
            (["result", "setups", 0, "parsed_moves"], 4),
            (["result", "setups", 0, "blocking"], True),
            (["result", "setups", 0, "collision", "scene"], []),
            (["result", "setups", 0, "collision", "checked_bodies"], ["holder"]),
            (["result", "setups", 0, "collision", "subsample"], 9),
            (["result", "setups", 0, "collision", "booleans_evaluated"], 19),
            (["result", "setups", 0, "collision", "potential_booleans"], 21),
            (["result", "setups", 0, "collision", "not_checked"], []),
            (["result", "setups", 0, "simulation", "samples_evaluated"], 36),
            (["result", "setups", 0, "simulation", "b_only_mm3"], 19.63),
            (["result", "setups", 0, "simulation", "min_resolvable_mm3"], 0.0),
            (["result", "setups", 0, "simulation", "max_deviation_mm"], 1.0),
            (["result", "setups", 0, "simulation", "common_mm3"], 10**400),
            (["result", "setups", 0, "simulation", "budgets", "gouge_budget_mm3"], 200.0),
        ]
        for path, value in variants:
            obj = copy.deepcopy(self.result)
            target = obj
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.check(obj)

    def test_every_frozen_blob_hash_is_required(self):
        for key in self.epoch["blobs"]:
            obj = copy.deepcopy(self.epoch)
            obj["blobs"][key] = base64.b64encode(b"corrupt present").decode()
            with self.subTest(blob=key), self.assertRaises(ValueError):
                validate(canonical(obj))
            obj = copy.deepcopy(self.epoch)
            del obj["blobs"][key]
            with self.subTest(missing=key), self.assertRaises((ValueError, KeyError)):
                validate(canonical(obj))

    def test_native_and_bundle_must_be_linked(self):
        obj = copy.deepcopy(self.epoch)
        obj["input_refs"]["parts"]["work"]["artifact_ref"] = obj["input_refs"]["parts"]["clamp"][
            "artifact_ref"
        ]
        with self.assertRaises(ValueError):
            validate(canonical(obj))

    def test_no_current_pointer_fallback(self):
        obj = copy.deepcopy(self.epoch)
        obj["input_refs"]["pointers"]["operation"] = "CURRENT"
        with self.assertRaises(ValueError):
            validate(canonical(obj))
        self.assertTrue(blob_of(obj["input_refs"]["config"]).startswith("sha256:"))

    def test_symlink_and_sparse_oversize_refused_before_read(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "large"
            with path.open("wb") as file:
                file.truncate(1024**3)
            with self.assertRaises(ValueError):
                read_regular(path, 1024)
            link = Path(root) / "link"
            link.symlink_to(path)
            with self.assertRaises(OSError):
                read_regular(link, 1024)

    def test_normative_ceiling_not_relaxed(self):
        for profile in (
            native.NativeProfile(seconds=121),
            native.NativeProfile(memory=4 * 1024**3 + 1),
            native.NativeProfile(tasks=1025),
            native.NativeProfile(cpu_percent=201),
        ):
            with self.assertRaises(ValueError):
                profile.validate()

    def test_public_and_historical_routes_delegate_to_native_not_legacy_owner(self):
        from hephaestus.core import cam_check, native_cam_public

        sentinel = object()
        with (
            patch.object(
                cam_check, "_legacy_run_cam_request", side_effect=AssertionError("legacy called")
            ),
            patch.object(native_cam_public, "run_request", return_value=sentinel) as native_run,
        ):
            for kind in ("program", "setup"):
                for historical in (False, True):
                    request = {"kind": kind, "historical": historical}
                    self.assertIs(cam_check._run_cam_request(request, timeout_s=1), sentinel)
                    native_run.assert_called_with(request, timeout_s=1)


if __name__ == "__main__":
    unittest.main()

"""F01 census controls: real frozen indexes, independent identity expectations.

No host OCCT. Numerical topology types are native evidence, not a host oracle.
"""

import base64
import copy
import unittest
from dataclasses import replace

from hephaestus.core.cam_status import program_blockers
from hephaestus.core.executor.sandbox import native_cam_execution as native
from hephaestus.core.executor.sandbox.execution_mvp_protocol import canonical, decode, digest
from hephaestus.core.executor.sandbox.native_cam_coverage import validate_coverage
from hephaestus.core.executor.sandbox.native_cam_input import FrozenStore, blob_of, validate
from hephaestus.core.native_cam_public import _status
from test_native_cam_execution import FIXTURE, expected_result


class CoverageCensusTests(unittest.TestCase):
    def setUp(self):
        self.epoch = validate(FIXTURE.read_bytes())
        self.result, self.descriptor = expected_result(self.epoch)
        self.row = self.result["result"]["setups"][0]
        self.store, self.states, _ = native.context(self.epoch)
        self.stock = self.states["stock"].active[0]
        self.ops = list(self.states["operation"].active)
        ref = self.epoch["input_refs"]["parts"]["work"]["bundle_ref"]
        self.bundle = decode(self.store.blobs.get(blob_of(ref)))
        self.source = decode(self.store.blobs.get(blob_of(self.bundle["result"]["source_map_ref"])))

    def add_tag(self, name, face):
        self.bundle["geometry_index"]["tags"].append(name)
        self.source["tags"][name] = {"kind": "face", "solid": 0, "topo_index": face}

    def freeze(self):
        def put(old, doc):
            key = "sha256:" + digest(canonical(doc))
            self.epoch["blobs"].pop(blob_of(old))
            self.epoch["blobs"][key] = base64.b64encode(canonical(doc)).decode()
            return key

        old = self.bundle["result"]["source_map_ref"]
        self.bundle["result"]["source_map_ref"] = "artifact:source-map:" + put(old, self.source)
        part = self.epoch["input_refs"]["parts"]["work"]
        part["bundle_ref"] = "artifact:build-bundle:" + put(part["bundle_ref"], self.bundle)
        validate(canonical(self.epoch))
        self.store = FrozenStore(self.epoch["blobs"])

    def check(self):
        validate_coverage(self.row, self.epoch, self.store, self.states, self.stock, self.ops)

    def recount(self):
        f = self.row["coverage_details"]
        self.row["coverage_counts"] = {k: len(f[k]) for k in ("covered", "uncovered", "occlusions")}
        self.row["coverage"] = "uncovered" if f["uncovered"] else "covered"
        self.row["blocking"] = bool(f["uncovered"] or f["occlusions"])

    def test_original_f01_and_balanced_omission_extra_duplicate(self):
        for value in (0, 2):
            bad = copy.deepcopy(self.result)
            bad["result"]["setups"][0]["coverage_counts"]["covered"] = value
            with self.subTest(original=value), self.assertRaises(ValueError):
                native.validate_result(
                    canonical(bad), self.result["binding"], self.descriptor, self.epoch
                )
        original = copy.deepcopy(self.row)
        for rows in (
            [],
            [{"tag": "work:drill_extra", "operation": "drill"}],
            original["coverage_details"]["covered"] * 2,
        ):
            self.row = copy.deepcopy(original)
            self.row["coverage_details"]["covered"] = rows
            self.recount()
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                self.check()

    def test_aliases_are_tags_not_unique_topologies(self):
        self.add_tag("drill_alias", 6)
        self.freeze()
        with self.assertRaises(ValueError):
            self.check()
        self.row["coverage_details"]["covered"].append(
            {"tag": "work:drill_alias", "operation": "drill"}
        )
        self.recount()
        self.check()
        status = _status(self.row, self.epoch["input_refs"], "test-toolchain", self.states)
        self.assertEqual(len(status.coverage.covered), 2)
        self.assertEqual(len(status.operations), 1)
        self.assertFalse(program_blockers(status.to_json()))

    def test_mixed_prefix_census_noncam_and_keepout_excluded(self):
        for tag, face in [
            ("pocket_b", 0),
            ("face_c", 1),
            ("profile_d", 2),
            ("mill_e", 3),
            ("keepout_scene", 4),
            ("datum_other", 5),
            ("drill_", 7),
        ]:
            self.add_tag(tag, face)
        self.freeze()
        self.row["coverage_details"]["uncovered"] = [
            {"tag": "work:" + tag, "reason": "no_operation"}
            for tag in ("face_c", "mill_e", "pocket_b", "profile_d")
        ]
        self.recount()
        self.check()
        status = _status(self.row, self.epoch["input_refs"], "test-toolchain", self.states)
        self.assertEqual(len(status.coverage.uncovered), 4)
        self.assertTrue(program_blockers(status.to_json()))
        self.row["coverage_details"]["uncovered"].pop()
        self.recount()
        with self.assertRaises(ValueError):
            self.check()

    def global_op(self, *, duplicate=False, withdrawn=False):
        self.add_tag("drill_b", 7)
        self.freeze()
        setup = replace(self.states["setup"].active[0], id="other", withdrawn=withdrawn)
        self.states["setup"] = replace(
            self.states["setup"], entries=(*self.states["setup"].entries, setup)
        )
        op = replace(
            self.ops[0],
            id="other-op",
            setup="other",
            feature="work:drill_a" if duplicate else "work:drill_b",
        )
        self.states["operation"] = replace(self.states["operation"], entries=(*self.ops, op))
        return op

    def test_global_claim_refused_and_withdrawn_controls(self):
        self.global_op()
        self.row["coverage_details"]["covered"].append(
            {"tag": "work:drill_b", "operation": "other-op"}
        )
        self.recount()
        self.check()
        self.row["coverage_details"]["covered"].pop()
        self.row["coverage_details"]["uncovered"] = [
            {"tag": "work:drill_b", "reason": "operation_refused", "operation": "other-op"}
        ]
        self.recount()
        self.check()
        self.states["setup"] = replace(
            self.states["setup"], entries=self.states["setup"].entries[:1]
        )
        with self.assertRaises(ValueError):
            self.check()
        self.row["coverage_details"]["uncovered"] = [
            {"tag": "work:drill_b", "reason": "no_operation"}
        ]
        self.recount()
        self.check()

    def test_global_duplicate_claim_never_covered_even_through_alias(self):
        self.add_tag("drill_alias", 6)
        self.global_op(duplicate=True)
        self.row["coverage_details"]["covered"] = []
        self.row["coverage_details"]["uncovered"] = [
            {
                "tag": "work:" + tag,
                "reason": "duplicate_feature_claim",
                "operations": ["drill", "other-op"],
                "setups": ["setup", "other"],
            }
            for tag in ("drill_a", "drill_alias")
        ] + [{"tag": "work:drill_b", "reason": "no_operation"}]
        self.recount()
        self.check()
        self.row["coverage_details"]["uncovered"][0]["operations"] = ["drill"]
        with self.assertRaises(ValueError):
            self.check()

    def test_unrelated_global_missing_part_and_unindexed_placement_do_not_claim(self):
        setup = replace(self.states["setup"].active[0], id="other")
        self.states["setup"] = replace(
            self.states["setup"], entries=(*self.states["setup"].entries, setup)
        )
        missing = replace(self.ops[0], id="missing", setup="other", feature="missing:drill_x")
        self.states["operation"] = replace(self.states["operation"], entries=(*self.ops, missing))
        self.check()
        self.source["tags"]["drill_unindexed"] = copy.deepcopy(self.source["tags"]["drill_a"])
        self.freeze()
        unindexed = replace(missing, feature="work:drill_unindexed")
        self.states["operation"] = replace(self.states["operation"], entries=(*self.ops, unindexed))
        self.check()

    def test_untagged_bore_complete_and_deduplicated_and_any_tag_suppresses(self):
        faces = self.row["coverage_details"]["topology"][0]["solids"][0]
        faces[0] = faces[1] = [20.0, 10.0, 4.0, 2.0]
        self.row["coverage_details"]["uncovered"] = [
            {"tag": None, "part": "work", "solid": 0, "face": 0, "reason": "untagged_bore"}
        ]
        self.recount()
        self.check()
        for wrong in (
            [],
            self.row["coverage_details"]["uncovered"] * 2,
            [{"tag": None, "part": "clamp", "solid": 0, "face": 0, "reason": "untagged_bore"}],
        ):
            original = self.row["coverage_details"]["uncovered"]
            self.row["coverage_details"]["uncovered"] = wrong
            self.recount()
            with self.assertRaises(ValueError):
                self.check()
            self.row["coverage_details"]["uncovered"] = original
        self.add_tag("datum_cylinder", 1)
        self.freeze()
        self.row["coverage_details"]["uncovered"] = []
        self.recount()
        self.check()

    def test_face_part_solid_census_omissions_extras_and_types(self):
        original = copy.deepcopy(self.row)
        for change in ("part", "solid", "face", "extra", "nan", "boolean"):
            self.row = copy.deepcopy(original)
            topology = self.row["coverage_details"]["topology"]
            if change == "part":
                topology.clear()
            if change == "solid":
                topology[0]["solids"].clear()
            if change == "face":
                topology[0]["solids"][0].pop()
            if change == "extra":
                topology[0]["solids"][0].append(None)
            if change == "nan":
                topology[0]["solids"][0][6][0] = float("nan")
            if change == "boolean":
                topology[0]["solids"][0][6][0] = True
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.check()

    def test_occlusion_identities_and_public_blocking(self):
        later = replace(self.ops[0], id="face-op", kind="face", feature="work:face_top")
        self.ops.append(later)
        self.add_tag("face_top", 2)
        self.freeze()
        self.states["operation"] = replace(self.states["operation"], entries=tuple(self.ops))
        self.row["coverage_details"]["covered"].append(
            {"tag": "work:face_top", "operation": "face-op"}
        )
        occlusion = {
            "reason": "feature_occluded_by_order",
            "operation": "drill",
            "occluded_by": "face-op",
            "feature": "work:drill_a",
            "occluding_feature": "work:face_top",
        }
        self.row["coverage_details"]["occlusions"] = [occlusion]
        self.recount()
        self.check()
        status = _status(self.row, self.epoch["input_refs"], "test-toolchain", self.states)
        self.assertEqual(len(status.coverage.occlusions), 1)
        self.assertTrue(program_blockers(status.to_json()))
        self.row["coverage_details"]["occlusions"].append(occlusion)
        self.recount()
        with self.assertRaises(ValueError):
            self.check()


if __name__ == "__main__":
    unittest.main()

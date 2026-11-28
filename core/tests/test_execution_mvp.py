# Copyright 2026 The Hephaestus Authors
# SPDX-License-Identifier: Apache-2.0
"""Fast, no-process unit evidence; live qualification is execution_mvp_live.py."""

import json
import math
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from hephaestus.core.executor.sandbox import execution_mvp as runtime
from hephaestus.core.executor.sandbox.execution_mvp_protocol import (
    Profile,
    canonical,
    decode,
    digest,
    geometry,
    request,
    validate_result,
)

DATA = b'{"width_mm":24,"height_mm":16,"depth_mm":1,"feed_mm_min":120}'


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        self.req = request(DATA, "a" * 32, Profile(), "b" * 64)
        self.result = {
            "binding": self.req["binding"],
            "result": {
                "geometry": json.loads(DATA),
                "verification_scope": "pure_rectangle_round_trip_only",
                "program_sha256": (
                    "b02f3994f408a977565cd2049aadd96c9c9a5b98b3ce185b82bf3e8acf045ee7"
                ),
                "moves": 7,
                "round_trip": "round_trip_identical",
            },
        }

    def test_valid_bound_envelope(self):
        self.assertEqual(
            validate_result(canonical(self.result), self.req["binding"], DATA), self.result
        )

    def test_bad_inputs(self):
        for data in (
            b"{}",
            DATA.replace(b"24", b"true"),
            DATA.replace(b"24", b"NaN"),
            DATA.replace(b"24", b"-2"),
            b"x" * 4097,
        ):
            with self.subTest(data=data[:50]), self.assertRaises(ValueError):
                geometry(data)

    def test_huge_integers_in_every_field(self):
        for field in json.loads(DATA):
            for value in (10**400, -(10**400)):
                data = canonical(json.loads(DATA) | {field: value})
                self.assertLessEqual(len(data), 4096)
                with (
                    self.subTest(field=field, sign=value > 0),
                    self.assertRaisesRegex(ValueError, field),
                ):
                    geometry(data)

    def test_numeric_boundaries_in_every_field(self):
        for field in json.loads(DATA):
            for value in (math.nextafter(0.0, 1.0), 0.001, 1, 1000, 1000.0):
                obj = json.loads(DATA) | {field: value}
                with self.subTest(field=field, value=value):
                    self.assertEqual(geometry(canonical(obj)), obj)
            for value in (-1, 0, -0.0, math.nextafter(1000.0, math.inf), 1001):
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    geometry(canonical(json.loads(DATA) | {field: value}))

    def test_strict_types_and_nonfinite_in_every_field(self):
        invalid_types: tuple[object, ...] = (True, False, None, "24", [], {})
        for field in json.loads(DATA):
            for value in invalid_types:
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    geometry(canonical(json.loads(DATA) | {field: value}))
            for token in ("NaN", "Infinity", "-Infinity", "1e400", "-1e400", "1e-400"):
                data = canonical(json.loads(DATA) | {field: "TOKEN"})
                data = data.replace(b'"TOKEN"', token.encode())
                with self.subTest(field=field, token=token), self.assertRaises(ValueError):
                    geometry(data)

    def test_bounded_deep_json(self):
        for data in (
            b"[" * 4096,
            b"[" * 2047 + b"0" + b"]" * 2047,
            DATA.replace(b"24", b"[" * 1500 + b"0" + b"]" * 1500),
            DATA.replace(b"24", b"[" * 4000 + b"0"),
            DATA.replace(b"24", b'{"a":' * 650 + b"0" + b"}" * 650),
            DATA.replace(b"24", b'{"a":' * 650 + b"0"),
        ):
            self.assertLessEqual(len(data), 4096)
            with self.subTest(prefix=data[:30], size=len(data)), self.assertRaises(ValueError):
                geometry(data)

    def test_duplicate_keys(self):
        with self.assertRaises(ValueError):
            decode(b'{"a":1,"a":2}')

    def test_invalid_envelopes(self):
        bad: list[bytes] = []
        for key, value in (
            ("moves", True),
            ("program_sha256", "wrong"),
            ("round_trip", "round_trip_diverged"),
            ("path", "../../foo"),
        ):
            obj = json.loads(canonical(self.result))
            obj["result"][key] = value
            bad.append(canonical(obj))
        obj = json.loads(canonical(self.result))
        obj["binding"]["job"] = "c" * 32
        bad.extend((canonical(obj), canonical(self.result) + b" ", b"x" * (1024**2 + 1)))
        for data in bad:
            with self.subTest(data=data[:80]), self.assertRaises(ValueError):
                validate_result(data, self.req["binding"], DATA)

    def test_geometry_is_checked_not_just_a_valid_hash(self):
        self.result["result"]["program_sha256"] = digest(b"different program")
        with self.assertRaisesRegex(ValueError, "frozen rectangle"):
            validate_result(canonical(self.result), self.req["binding"], DATA)

    def test_text_and_unbound_results_are_refused(self):
        with self.assertRaisesRegex(ValueError, "frozen input required"):
            validate_result(canonical(self.result), self.req["binding"])
        self.result["result"]["program"] = "G0 X0 Y0 Z5\n"
        with self.assertRaises(ValueError):
            validate_result(canonical(self.result), self.req["binding"], DATA)

    def test_full_emitter_parser_oracle_in_memory(self):
        import importlib.util

        worker_path = Path(runtime.__file__).with_name("execution_mvp_worker.py")
        spec = importlib.util.spec_from_file_location("fixture_worker", worker_path)
        assert spec is not None and spec.loader is not None
        worker = importlib.util.module_from_spec(spec)
        from hephaestus.core.executor.sandbox import execution_mvp_protocol

        with patch.dict("sys.modules", {"execution_mvp_protocol": execution_mvp_protocol}):
            spec.loader.exec_module(worker)
        for width, height, depth, feed in (
            (24, 16, 1, 120),
            (1000, 0.125, 0.5, 1000),
            (0.001, 2, 3, 1),
        ):
            data = canonical(
                dict(width_mm=width, height_mm=height, depth_mm=depth, feed_mm_min=feed)
            )
            req = request(data, "a" * 32, Profile(), "b" * 64)
            result = worker.compute(req)
            validate_result(canonical(result), req["binding"], data)
            self.assertNotIn("program", result["result"])
            # Independently freeze every emitted move, not only its verdict/hash syntax.
            from hephaestus.core.cam_text import parse_program

            with patch.object(worker, "emit_program", wraps=worker.emit_program) as emitter:
                worker.compute(req)
            moves, post = emitter.call_args.args
            program = worker.emit_program(moves, post)
            parsed = parse_program(program)
            self.assertEqual(
                [(m.kind, m.x, m.y, m.z) for m in parsed.moves],
                [
                    ("rapid", 0, 0, 5),
                    ("linear", 0, 0, -depth),
                    ("linear", width, 0, -depth),
                    ("linear", width, height, -depth),
                    ("linear", 0, height, -depth),
                    ("linear", 0, 0, -depth),
                    ("rapid", 0, 0, 5),
                ],
            )
            self.assertEqual(result["result"]["program_sha256"], digest(program))

    def test_profile_bounds_and_exact_input_binding(self):
        self.assertNotEqual(
            self.req["binding"]["input_sha256"],
            request(DATA + b" ", "a" * 32, Profile(), "b" * 64)["binding"]["input_sha256"],
        )
        for profile in (
            Profile(tasks=1),
            Profile(memory=2**31),
            Profile(seconds=61),
            Profile(tasks=True),
        ):
            with self.assertRaises(ValueError):
                profile.validate()


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.name = runtime.PREFIX + "a" * 32 + ".service"
        self.initial = {
            "Id": self.name,
            "LoadState": "loaded",
            "InvocationID": "b" * 32,
            "ControlGroup": "/old",
            "ControlGroupId": 7,
        }
        self.final = self.initial | {
            "ControlGroup": "",
            "ActiveState": "inactive",
            "MainPID": 0,
            "ControlPID": 0,
        }

    def test_missing_unit_is_not_success(self):
        manager = Mock()
        manager.call.side_effect = runtime.Unknown("missing")
        with self.assertRaises(runtime.Unknown):
            runtime.confirmed(manager, self.name, self.initial, self.final, self.path / "absent")

    def test_reused_invocation_and_cgroup_refused(self):
        for fields in (
            {"InvocationID": "c" * 32},
            {"ControlGroup": "/different"},
            {"ControlGroupId": 88, "ControlGroup": "/old"},
        ):
            with self.assertRaises(runtime.Unknown):
                runtime.check_identity(self.final | fields, self.name, self.initial)

    def test_positive_empty_manager_with_retained_cgroup_id(self):
        manager = Mock()
        manager.call.return_value = []
        self.assertTrue(
            runtime.confirmed(manager, self.name, self.initial, self.final, self.path / "absent")
        )
        # This is UNIT evidence, not a fabricated live manager receipt.

    def test_population_or_processes_refused(self):
        manager = Mock()
        manager.call.return_value = [("x", 123, "actor")]
        with self.assertRaises(runtime.Unknown):
            runtime.confirmed(manager, self.name, self.initial, self.final, self.path / "absent")

    def test_atomic_create_only_and_no_worker_paths(self):
        target = runtime.publish(self.path, "a" * 32, b"complete")
        self.assertEqual(Path(target).read_bytes(), b"complete")
        with self.assertRaises(FileExistsError):
            runtime.publish(self.path, "a" * 32, b"changed")
        self.assertEqual(Path(target).read_bytes(), b"complete")
        self.assertEqual(len(list(self.path.iterdir())), 1)

    def test_symlink_publication_and_input_rejected(self):
        name = "b" * 32
        victim = self.path / "victim"
        victim.write_bytes(b"unrelated")
        (self.path / (name + ".json")).symlink_to(victim)
        with self.assertRaises(FileExistsError):
            runtime.publish(self.path, name, b"changed")
        self.assertEqual(victim.read_bytes(), b"unrelated")

    def test_restart_quarantine_and_inconclusive_even_if_cleanup_confirmed(self):
        for prior in (
            {},
            {"cleanup": "unknown"},
            {"cleanup": "confirmed", "status": "inconclusive"},
        ):
            with tempfile.TemporaryDirectory(dir=self.path) as temp:
                state = Path(temp)
                job = state / ("job-" + "d" * 32)
                job.mkdir()
                if prior:
                    runtime.save(job / "receipt.json", prior)
                with (
                    self.assertRaises(runtime.Unavailable),
                    patch.object(runtime, "Manager") as manager,
                ):
                    runtime.run(self.path / "none", self.path / "out", state)
                manager.assert_not_called()

    def test_cancel_retained_and_no_replay(self):
        job = "a" * 32
        directory = self.path / ("job-" + job)
        directory.mkdir()
        runtime.save(directory / "intent.json", {})
        runtime.cancel(self.path, job)
        self.assertTrue((directory / "cancel").exists())
        with self.assertRaises(FileExistsError):
            runtime.cancel(self.path, job)
        runtime.save(directory / "receipt.json", {})
        with self.assertRaises(ValueError):
            runtime.cancel(self.path, job)

    def test_cancel_cannot_be_accepted_after_locked_terminal_decision(self):
        job = "c" * 32
        directory = self.path / ("job-" + job)
        directory.mkdir()
        runtime.save(directory / "intent.json", {})
        entered = threading.Event()
        errors: list[Exception] = []

        def attempt_cancel() -> None:
            entered.set()
            try:
                runtime.cancel(self.path, job)
            except Exception as exc:
                errors.append(exc)

        with runtime.decision_lock(directory):
            thread = threading.Thread(target=attempt_cancel)
            thread.start()
            self.assertTrue(entered.wait(2), "cancellation caller did not enter")
            runtime.save(directory / "receipt.json", {"status": "success"})
        thread.join(timeout=2)
        self.assertFalse(thread.is_alive(), "cancellation caller did not finish")
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], ValueError)
        self.assertFalse((directory / "cancel").exists())

    def test_actual_symlink_input_admission(self):
        source = self.path / "source.json"
        source.write_bytes(DATA)
        link = self.path / "input.json"
        link.symlink_to(source)
        manager = Mock()
        manager.outstanding.return_value = []
        with (
            patch.object(runtime, "Manager", return_value=manager),
            patch.object(runtime, "headroom", return_value={}),
            self.assertRaises(OSError),
        ):
            runtime.run(link, self.path / "output", self.path / "state")
        manager.start.assert_not_called()
        manager.close.assert_called_once()

    def test_private_directory(self):
        bad = self.path / "bad"
        bad.mkdir(mode=0o755)
        with self.assertRaises(ValueError):
            runtime.private_dir(bad)

    def test_manager_failure_closes_all_pipes(self):
        before = set(os.listdir("/proc/self/fd"))
        manager = Mock()
        manager.start.side_effect = runtime.Unknown("query failure at submit")
        req = request(DATA, "a" * 32, Profile(), "b" * 64)
        # White-box collector test: deliberately exercise failed submission before a unit exists.
        receipt = runtime._execute(  # pyright: ignore[reportPrivateUsage]
            manager, self.name, req, Profile(), [], self.path, self.path
        )
        self.assertEqual(receipt["cleanup"], "unknown")
        self.assertEqual(receipt["status"], "inconclusive")
        self.assertEqual(set(os.listdir("/proc/self/fd")), before)
        self.assertIsNone(receipt["published"])


if __name__ == "__main__":
    unittest.main()

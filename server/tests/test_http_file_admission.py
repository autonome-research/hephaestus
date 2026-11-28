"""Actual Starlette raw-byte ingress, with private project and no model agent."""
from __future__ import annotations

import asyncio
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from hephaestus.core.cli_import import AdmissionIndex
from hephaestus.core.project_store.references import ReferenceRegistry
from hephaestus.testing.workspace import uuid7, workspace


def upload(
    web, data: bytes, name: str, category: str = "reference", *,
    key=None, units=None, token=None, **extra,
):
    headers = {
        "Content-Type": "application/octet-stream", "X-Heph-Filename": name,
        "X-Heph-Kind": category,
        "Authorization": f"Bearer {web.runtime.token if token is None else token}",
        "Idempotency-Key": key or uuid7(), **extra,
    }
    if units is not None:
        headers["X-Heph-Units"] = units
    return web.client.post("/api/v1/files", content=data, headers=headers)


def test_real_bytes_reference_and_replay_and_no_clobber(tmp_path: Path) -> None:
    from hephaestus.contract.tools_decl import TOOLS_BY_NAME

    assert "add_reference" not in TOOLS_BY_NAME
    assert "admit_file" not in TOOLS_BY_NAME
    with workspace(tmp_path / "one") as web:
        data = b"Handle drawing: diameter 14 mm; length 90 mm.\n"
        key = uuid7()
        first = upload(web, data, "handle.txt", key=key)
        assert first.status_code == 200, first.text
        body = first.json()
        assert body["sha256"] == "sha256:" + sha256(data).hexdigest()
        assert body["identity"] == "artifact:reference:" + body["sha256"]
        registry = ReferenceRegistry(web.runtime.layout, web.runtime.store)
        assert registry.payload(registry.get("handle.txt")) == data
        assert registry.pages(registry.get("handle.txt")) == (data.decode(),)
        listed = web.dispatch("list_references", {}, entry="file-list")
        assert any(
            row["name"] == "handle.txt" and row["sha256"] == body["sha256"] for row in listed
        )
        read = web.dispatch("read_reference", {"name": "handle.txt"}, entry="file-read")
        assert "diameter 14 mm" in str(read)
        generation = registry.state().generation
        replay = upload(web, data, "handle.txt", key=key)
        assert replay.status_code == 200 and replay.json()["replayed"] is True
        assert registry.state().generation == generation
        assert upload(web, b"other", "handle.txt").status_code == 409
        assert registry.payload(registry.get("handle.txt")) == data
        mismatch = upload(web, b"other", "handle.txt", key=key)
        assert mismatch.status_code == 409
        assert mismatch.json()["reason"] == "key_payload_mismatch"


def test_commit_failure_after_real_admission_replays_one_registry_entry(tmp_path: Path) -> None:
    from starlette.testclient import TestClient

    with workspace(tmp_path / "one") as web:
        data = b"synthetic handle blueprint: diameter 14 mm\n"
        key = uuid7()
        real_commit = web.runtime.ledger.commit
        failed = False

        def fail_once(op_id, digest, result):
            nonlocal failed
            if "/files" in op_id and not failed:
                failed = True
                # This is AFTER actual admit_file, never a mocked admission.
                registry = ReferenceRegistry(web.runtime.layout, web.runtime.store)
                assert registry.payload(registry.get("handle.txt")) == data
                raise RuntimeError("synthetic ledger commit fault")
            return real_commit(op_id, digest, result)

        with patch.object(web.runtime.ledger, "commit", side_effect=fail_once):
            with TestClient(web.app, raise_server_exceptions=False) as client:
                headers = {"Authorization": f"Bearer {web.runtime.token}",
                           "Content-Type": "application/octet-stream",
                           "X-Heph-Filename": "handle.txt", "X-Heph-Kind": "reference",
                           "Idempotency-Key": key}
                first = client.post("/api/v1/files", content=data, headers=headers)
                assert first.status_code == 500
                registry = ReferenceRegistry(web.runtime.layout, web.runtime.store)
                generation = registry.state().generation
                assert len(registry.state().entries) == 1
                replay = client.post("/api/v1/files", content=data, headers=headers)
                assert replay.status_code == 200 and replay.json()["sha256"] == "sha256:" + sha256(data).hexdigest()
                assert "replayed" not in replay.json()  # first receipt commit, not a stored replay
                recorded = client.post("/api/v1/files", content=data, headers=headers)
                assert recorded.status_code == 200 and recorded.json()["replayed"] is True
                assert registry.state().generation == generation
                assert len(registry.state().entries) == 1
                assert registry.payload(registry.get("handle.txt")) == data
                assert client.post("/api/v1/files", content=b"changed", headers=headers).json()["reason"] == "key_payload_mismatch"
        assert failed


def test_malformed_key_does_not_reflect_synthetic_bearer_or_path(tmp_path: Path) -> None:
    with workspace(tmp_path / "one") as web:
        for marker in (web.runtime.token, "/synthetic-private/never-echo"):
            response = upload(web, b"synthetic evidence", "probe.txt", key=marker)
            assert response.status_code == 400
            assert response.json()["reason"] == "idempotency_key_malformed"
            assert response.json()["message"] == "Idempotency-Key must be a UUIDv7"
            assert marker.encode() not in response.content
        assert ReferenceRegistry(web.runtime.layout, web.runtime.store).state().entries == ()


def test_mesh_units_and_core_import_index(tmp_path: Path) -> None:
    with workspace(tmp_path / "one") as web:
        # Valid ASCII STL framing; geometry validation remains in secure build.
        data = (
            b"solid leg\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\n"
            b"vertex 1 0 0\nvertex 0 1 0\nendloop\nendfacet\nendsolid leg\n"
        )
        assert upload(web, data, "leg.stl", "import").status_code != 200
        accepted = upload(web, data, "leg.stl", "import", units="mm")
        assert accepted.status_code == 200, accepted.text
        assert (web.runtime.layout.imports_dir / "leg.stl").read_bytes() == data
        row = AdmissionIndex(web.runtime.layout, web.runtime.store).get("leg.stl")
        assert row is not None and row.units == "mm" and row.sha256 == accepted.json()["sha256"]
        assert upload(web, data, "leg.stl", "import", units="cm").status_code == 409
        assert upload(web, data, "leg.stl", "import", units="mm").status_code == 200
        assert AdmissionIndex(web.runtime.layout, web.runtime.store).get("leg.stl") == row
        assert upload(web, data, "different.stl", "import", units="inches").status_code == 400
        step = b"ISO-10303-21;\nEND-ISO-10303-21;"
        assert upload(web, step, "part.step", "import", units="mm").status_code == 400
        assert not (web.runtime.layout.imports_dir / "different.stl").exists()


def test_auth_traversal_symlink_badfile_and_limits(tmp_path: Path) -> None:
    with workspace(tmp_path / "one") as web:
        assert upload(web, b"x", "no.txt", token="wrong").status_code == 401
        for name in ("../a.txt", "/tmp/a.txt", "C:\\a.txt", "a..txt", "http:evil.txt"):
            assert upload(web, b"x", name).status_code == 400, name
        assert upload(web, b"junk", "fake.png").status_code == 400
        assert not (web.runtime.layout.references_dir / "fake.png").exists()
        assert upload(web, b"junk", "bad.stl", "import", units="mm").status_code == 400
        assert not (web.runtime.layout.imports_dir / "bad.stl").exists()
        assert upload(web, b"%PDF-junk", "bad.pdf").status_code == 400
        assert upload(web, b"not a CAD file", "fake.step", "import").status_code == 400
        assert upload(web, b"junk", "cad.exe", "import").status_code == 400
        assert upload(web, b"junk", "text.txt", **{"Content-Type": "text/plain"}).status_code == 400
        assert upload(web, b"junk", "extra.txt", **{"X-Extra": "z" * 4100}).status_code == 400
        target = tmp_path / "outside"
        target.write_bytes(b"untouched")
        (web.runtime.layout.references_dir / "link.txt").symlink_to(target)
        assert upload(web, b"new", "link.txt").status_code == 409
        assert target.read_bytes() == b"untouched"
        # A filename that already exists without an index must not be claimed.
        (web.runtime.layout.references_dir / "manual.txt").write_bytes(b"manual")
        assert upload(web, b"manual", "manual.txt").status_code == 409
        assert ReferenceRegistry(web.runtime.layout, web.runtime.store).state().entries == ()
        assert upload(web, b"x" * (8 * 1024 * 1024 + 1), "big.txt").status_code == 413
        assert not (web.runtime.layout.references_dir / "big.txt").exists()
        assert ReferenceRegistry(web.runtime.layout, web.runtime.store).state().entries == ()
        # Generator yields chunks: httpx omits Content-Length (chunked), so
        # this checks the running byte counter, not the declared-size shortcut.
        def chunks():
            for _ in range(9):
                yield b"z" * (1024 * 1024)
        chunked = web.client.post("/api/v1/files", content=chunks(), headers={
            "Authorization": f"Bearer {web.runtime.token}",
            "Content-Type": "application/octet-stream", "X-Heph-Filename": "chunked.txt",
            "X-Heph-Kind": "reference", "Idempotency-Key": uuid7(),
        })
        assert chunked.status_code == 413, chunked.text
        assert not (web.runtime.layout.references_dir / "chunked.txt").exists()
        assert list(web.runtime.layout.references_dir.glob(".heph-upload-*.tmp")) == []
        assert list(web.runtime.layout.imports_dir.glob(".heph-upload-*.tmp")) == []


def test_failed_registration_removes_staging_and_target(tmp_path: Path) -> None:
    from starlette.testclient import TestClient
    with workspace(tmp_path / "one") as web:
        with (
            patch.object(AdmissionIndex, "record", side_effect=RuntimeError("/private/secret")),
            TestClient(web.app, raise_server_exceptions=False) as client,
        ):
            result = client.post(
                "/api/v1/files", content=b"ISO-10303-21;\nEND-ISO-10303-21;",
                headers={
                    "Content-Type": "application/octet-stream", "X-Heph-Filename": "failed.step",
                    "X-Heph-Kind": "import", "Authorization": f"Bearer {web.runtime.token}",
                    "Idempotency-Key": uuid7(),
                },
            )
        assert result.status_code == 500
        assert "/private/secret" not in result.text
        assert not (web.runtime.layout.imports_dir / "failed.step").exists()
        assert list(web.runtime.layout.imports_dir.glob(".heph-upload-*.tmp")) == []
        assert AdmissionIndex(web.runtime.layout, web.runtime.store).get("failed.step") is None


def test_interrupted_body_never_registers(tmp_path: Path) -> None:
    with workspace(tmp_path / "one") as web:
        async def interrupted() -> list[dict]:
            queue = iter([
                {"type": "http.request", "body": b"partial", "more_body": True},
                {"type": "http.disconnect"},
            ])
            sent: list[dict] = []
            async def receive():
                return next(queue)
            async def send(message):
                sent.append(message)
            headers = [(b"authorization", f"Bearer {web.runtime.token}".encode()),
                       (b"content-type", b"application/octet-stream"),
                       (b"x-heph-filename", b"interrupted.txt"),
                       (b"x-heph-kind", b"reference"),
                       (b"idempotency-key", uuid7().encode())]
            scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                     "method": "POST", "path": "/api/v1/files", "raw_path": b"/api/v1/files",
                     "query_string": b"", "headers": headers, "scheme": "http",
                     "server": ("localhost", 80), "client": ("127.0.0.1", 1)}
            await web.app(scope, receive, send)
            return sent
        messages = asyncio.run(interrupted())
        assert any(m["type"] == "http.response.start" and m["status"] == 400 for m in messages)
        assert not (web.runtime.layout.references_dir / "interrupted.txt").exists()
        assert ReferenceRegistry(web.runtime.layout, web.runtime.store).state().entries == ()


def test_parallel_stream_is_refused_without_second_staging(tmp_path: Path) -> None:
    with workspace(tmp_path / "one") as web:
        async def scenario() -> tuple[list[dict], list[dict]]:
            entered = asyncio.Event()
            finish = asyncio.Event()
            def scope(name: str) -> dict:
                return {
                    "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                    "method": "POST", "path": "/api/v1/files", "raw_path": b"/api/v1/files",
                    "query_string": b"", "scheme": "http", "server": ("localhost", 80),
                    "client": ("127.0.0.1", 1),
                    "headers": [
                        (b"authorization", f"Bearer {web.runtime.token}".encode()),
                        (b"content-type", b"application/octet-stream"),
                        (b"x-heph-filename", name.encode()), (b"x-heph-kind", b"reference"),
                        (b"idempotency-key", uuid7().encode()),
                    ],
                }
            first_sent: list[dict] = []
            second_sent: list[dict] = []
            calls = 0
            async def slow_receive():
                nonlocal calls
                calls += 1
                if calls == 1:
                    entered.set()
                    return {"type": "http.request", "body": b"partial", "more_body": True}
                await finish.wait()
                return {"type": "http.disconnect"}
            async def full_receive():
                return {"type": "http.request", "body": b"second", "more_body": False}
            async def first_send(message):
                first_sent.append(message)
            async def second_send(message):
                second_sent.append(message)
            first = asyncio.create_task(web.app(scope("slow.txt"), slow_receive, first_send))
            await entered.wait()
            await web.app(scope("second.txt"), full_receive, second_send)
            finish.set()
            await first
            return first_sent, second_sent
        first, second = asyncio.run(scenario())
        assert any(m["type"] == "http.response.start" and m["status"] == 409 for m in second)
        assert any(m["type"] == "http.response.start" and m["status"] == 400 for m in first)
        assert ReferenceRegistry(web.runtime.layout, web.runtime.store).state().entries == ()
        assert not (web.runtime.layout.references_dir / "second.txt").exists()


def test_other_project_and_missing_key(tmp_path: Path) -> None:
    from hephaestus.http.app import build_app
    from hephaestus.http.runtime import WorkspaceRuntime
    from starlette.testclient import TestClient

    with workspace(tmp_path / "one") as one, workspace(tmp_path / "two") as two:
        # A separate serve on the same second private project with a distinct
        # bearer. One project's bearer MUST not authorize the other's serve.
        other = WorkspaceRuntime.open(two.root, token="second-private-token", serve_mode=False)
        try:
            with TestClient(build_app(other)) as client:
                headers = {
                    "Content-Type": "application/octet-stream", "X-Heph-Filename": "x.txt",
                    "X-Heph-Kind": "reference", "Authorization": f"Bearer {one.runtime.token}",
                    "Idempotency-Key": uuid7(),
                }
                denied = client.post("/api/v1/files", headers=headers, content=b"one")
                assert denied.status_code == 401
                assert not (two.runtime.layout.references_dir / "x.txt").exists()
        finally:
            other.close()
        assert not (one.runtime.layout.references_dir / "x.txt").exists()
        missing = two.client.post("/api/v1/files", content=b"would write", headers={
            "Authorization": f"Bearer {two.runtime.token}",
            "Content-Type": "application/octet-stream",
            "X-Heph-Filename": "missing.txt", "X-Heph-Kind": "reference",
        })
        assert missing.status_code == 400
        assert missing.json()["reason"] == "idempotency_key_required"
        assert not (two.runtime.layout.references_dir / "missing.txt").exists()

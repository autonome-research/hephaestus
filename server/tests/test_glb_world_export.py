"""Ordinary API bytes, independently decoded world geometry (not accessor bounds)."""
from __future__ import annotations

import json
import struct
from pathlib import Path

import numpy as np
import pytest
from build123d import Vertex, import_step
from hephaestus.testing.tools_fixture import scaffold
from hephaestus.testing.workspace import uuid7, workspace


def raw_world_vertices(data: bytes) -> tuple[dict, np.ndarray]:
    """Decode GLB buffers and recursively compose standard glTF TRS/matrices."""
    magic, version, length = struct.unpack_from('<4sII', data)
    assert (magic, version, length) == (b'glTF', 2, len(data))
    size, kind = struct.unpack_from('<II', data, 12)
    assert kind == 0x4E4F534A
    doc = json.loads(data[20:20 + size])
    binary_size, kind = struct.unpack_from('<II', data, 20 + size)
    assert kind == 0x004E4942
    binary = data[28 + size:28 + size + binary_size]
    points = []

    def visit(index, parent):
        node = doc['nodes'][index]
        if 'matrix' in node:
            local = np.array(node['matrix']).reshape(4, 4).T
        else:
            x, y, z, w = node.get('rotation', [0, 0, 0, 1])
            rotation = np.array([
                [1-2*(y*y+z*z), 2*(x*y-z*w), 2*(x*z+y*w)],
                [2*(x*y+z*w), 1-2*(x*x+z*z), 2*(y*z-x*w)],
                [2*(x*z-y*w), 2*(y*z+x*w), 1-2*(x*x+y*y)],
            ])
            local = np.eye(4)
            local[:3, :3] = rotation @ np.diag(node.get('scale', [1, 1, 1]))
            local[:3, 3] = node.get('translation', [0, 0, 0])
        world = parent @ local
        if 'mesh' in node:
            for primitive in doc['meshes'][node['mesh']]['primitives']:
                accessor = doc['accessors'][primitive['attributes']['POSITION']]
                assert accessor['componentType'] == 5126 and accessor['type'] == 'VEC3'
                view = doc['bufferViews'][accessor['bufferView']]
                start = view.get('byteOffset', 0) + accessor.get('byteOffset', 0)
                stride = view.get('byteStride', 12)
                for i in range(accessor['count']):
                    v = struct.unpack_from('<3f', binary, start+i*stride)
                    points.append((world @ np.array([*v, 1]))[:3])
        for child in node.get('children', []):
            visit(child, world)

    for root in doc['scenes'][doc.get('scene', 0)]['nodes']:
        visit(root, np.eye(4))
    return doc, np.array(points)


def assert_step_parity(points: np.ndarray, step: Path, *, planar: bool = True) -> None:
    shape = import_step(step)
    # Independent inverse of metres/Y-up: CAD millimetres are (x, -z, y).
    mm = points[:, [0, 2, 1]] * [1000, -1000, 1000]
    # Every emitted position lies on the BRep, not just inside its AABB.
    for p in np.unique(np.round(mm, 5), axis=0):
        assert shape.distance_to(Vertex(*p)) < 0.11
    if planar:
        expected = np.array([tuple(v.center()) for v in shape.vertices()])
        for p in expected:
            assert np.linalg.norm(mm-p, axis=1).min() < 0.002
        for p in mm:
            assert np.linalg.norm(expected-p, axis=1).min() < 0.002


CASES = {
    'node_b': 'part.geometry = Pos(75, 70, 84.5) * Box(130, 110, 45)\n',
    'translated': (
        'part.geometry = Pos(-37, 91, 23) * '
        '(Box(31, 17, 9) + Pos(21, 5, 0) * Box(17, 7, 9))\n'
    ),
    'rotated': (
        'part.geometry = Pos(47, -31, 63) * Rot(23, 37, 61) * '
        '(Box(31, 17, 9) + Pos(21, 5, 0) * Box(17, 7, 9))\n'
    ),
    'origin': 'part.geometry = Box(31, 17, 9)\n',
    'compound': (
        'a = Pos(-37, 91, 23) * Rot(23, 37, 61) * Box(31, 17, 9)\n'
        'a.label = "left"\n'
        'b = Pos(47, -31, 63) * Rot(31, 13, 47) * Box(7, 19, 11)\n'
        'b.label = "right"\n'
        'part.geometry = Compound(children=[a, b])\n'
    ),
}


@pytest.mark.parametrize('name', CASES)
def test_api_glb_world_matches_step(tmp_path: Path, name: str) -> None:
    root = scaffold(tmp_path / 'project')
    (root / 'parts' / 'widget.py').write_text(CASES[name])
    with workspace(root, scaffold=False) as web:
        built = web.post('/parts/widget/build', json={}, key=uuid7())
        assert built.status_code == 200, built.text
        for fmt, suffix in [('step', 'step'), ('gltf', 'glb')]:
            response = web.post('/parts/widget/export', json={
                'artifact_ref': built.json()['artifact_ref'], 'format': fmt,
            }, key=uuid7())
            assert response.status_code == 200, response.text
            blob = next(iter(response.json()['export_hashes'].values()))
            downloaded = web.get(f'/exports/{blob}/bytes')
            assert downloaded.status_code == 200
            (tmp_path / f'actual.{suffix}').write_bytes(downloaded.content)
        doc, points = raw_world_vertices((tmp_path / 'actual.glb').read_bytes())
        assert all(m.get('name', '').startswith('widget') for m in doc['meshes'])
        assert len(doc['meshes']) == (2 if name == 'compound' else 1)
        assert doc['asset']['extras']['units'] == 'metres'
        assert doc['asset']['extras']['up_axis'] == 'Y'
        assert 'selection_bundle_ref' not in doc['asset']['extras']
        if name == 'compound':
            assert {m['name'] for m in doc['meshes']} == {'widget/left', 'widget/right'}
        for index, mesh in enumerate(doc['meshes']):
            assert mesh['extras']['solid_index'] == index
            for face, primitive in enumerate(mesh['primitives']):
                assert primitive['extras']['face_index'] == face
        if name == 'node_b':
            np.testing.assert_allclose(points.min(axis=0), [.01, .062, -.125], atol=2e-8)
            np.testing.assert_allclose(points.max(axis=0), [.14, .107, -.015], atol=2e-8)
        assert_step_parity(points, tmp_path / 'actual.step')

"""Live ledger/resolver boundaries that successful geometry fixtures cannot cover."""

import pytest
from _g14b import declare_baseline, materials_index, operation_entry, setup_entry, tools_index
from hephaestus.core.machining import MachiningError, resolve_setup
from hephaestus.core.project_store.cam import (
    CamError,
    CamState,
    OperationEntry,
    operation_pass_bound,
)


def test_reactivated_operation_cannot_steal_an_active_feature(bench_copy) -> None:
    layout, store = bench_copy
    cam = CamState(layout, store)
    declare_baseline(cam)
    cam.operations.declare(operation_entry())
    cam.operations.withdraw("op-rect", "replaced")
    cam.operations.declare(operation_entry(id="replacement"))
    before = cam.operations.state().artifact_ref
    with pytest.raises(CamError) as error:
        cam.operations.update("op-rect", {"withdrawn": False}, "reactivate")
    assert error.value.reason == "duplicate_feature_claim"
    assert cam.operations.state().artifact_ref == before


def test_setup_order_is_a_strict_total_order(bench_copy) -> None:
    layout, store = bench_copy
    cam = CamState(layout, store)
    declare_baseline(cam)
    with pytest.raises(CamError) as error:
        cam.setups.declare(setup_entry(id="another"))
    assert error.value.reason == "invalid_setup"


@pytest.mark.parametrize(
    "ledger,entry,reason",
    [
        ("stock", "st-plate", "invalid_stock"),
        ("wcs", "w-g54", "invalid_wcs"),
        ("fixtures", "fx-vise", "invalid_fixture"),
        ("setups", "s-op1", "invalid_setup"),
    ],
)
def test_withdrawn_dependencies_never_resolve(bench_copy, tmp_path, ledger, entry, reason) -> None:
    layout, store = bench_copy
    cam = CamState(layout, store)
    declare_baseline(cam)
    cam.operations.declare(operation_entry())
    getattr(cam, ledger).withdraw(entry, "not available")
    with pytest.raises(MachiningError) as error:
        resolve_setup(
            layout,
            store,
            "s-op1",
            tools=tools_index(),
            materials=materials_index(),
            scratch=tmp_path,
        )
    assert error.value.reason == reason


def test_unpinned_registry_never_resolves(bench_copy, tmp_path) -> None:
    from _g14b import REGISTRIES
    from hephaestus.core.registry import load_registry
    from hephaestus.core.registry._tools import ToolsIndex

    layout, store = bench_copy
    cam = CamState(layout, store)
    declare_baseline(cam)
    cam.operations.declare(operation_entry())
    with pytest.raises(MachiningError) as error:
        resolve_setup(
            layout,
            store,
            "s-op1",
            tools=ToolsIndex(load_registry(REGISTRIES / "tools")),
            materials=materials_index(),
            scratch=tmp_path,
        )
    assert error.value.reason == "registry_unpinned"


def test_nonrepresentable_declaration_is_named_not_overflow() -> None:
    with pytest.raises(CamError) as error:
        OperationEntry.from_json(operation_entry(depth_mm=10**400))
    assert error.value.reason == "invalid_operation"


def test_finite_extreme_pass_arithmetic_does_not_overflow() -> None:
    operation = OperationEntry.from_json(
        operation_entry(depth_mm=1e308, stepdown_mm=1e-308, stepover_mm=1e-308)
    )
    levels, loops, passes = operation_pass_bound(operation, (120.0, 80.0, 20.0))
    assert levels > 20000 and loops > 20000 and passes == levels * loops

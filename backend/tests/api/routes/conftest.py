from collections.abc import Generator

import pytest


def _allow_legacy_capacity_writes_for_phase5a() -> None:
    return None


# Phase 5 Batch 5a retirement boundary:
# Legacy capacity/planning write endpoints are archived and frozen in production (410 Gone).
# Existing tests marked `legacy_write_phase5a` keep running under this test-only override
# until those legacy write suites are retired in Phase 5 Batch 5a.
@pytest.fixture(autouse=True)
def _legacy_write_phase5a_override(
    request: pytest.FixtureRequest,
) -> Generator[None]:
    if request.node.get_closest_marker("legacy_write_phase5a") is None:
        yield
        return
    # Import lazily so pytest_sessionstart configures the isolated test DATABASE_URL first.
    from app.api.legacy_freeze import require_legacy_capacity_writes_unfrozen
    from app.main import app

    previous = app.dependency_overrides.get(require_legacy_capacity_writes_unfrozen)
    app.dependency_overrides[require_legacy_capacity_writes_unfrozen] = (
        _allow_legacy_capacity_writes_for_phase5a
    )
    try:
        yield
    finally:
        if previous is None:
            app.dependency_overrides.pop(require_legacy_capacity_writes_unfrozen, None)
        else:
            app.dependency_overrides[require_legacy_capacity_writes_unfrozen] = previous

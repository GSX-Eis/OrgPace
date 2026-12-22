from dataclasses import replace

import pytest


@pytest.fixture
def normal_update_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Generic single-confirmation change; the real high-risk flow has its own test."""
    from app.domains.admin_assistant import registry as r  # app import after DB setup

    monkeypatch.setitem(
        r.FUNCTIONS,
        "update_update_settings",
        replace(r.FUNCTIONS["update_update_settings"], risk="normal"),
    )

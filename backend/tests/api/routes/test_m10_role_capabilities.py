from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.authz.principal import Principal
from app.domains.capability.models import CapabilityDefinition
from app.domains.capability.service import get_schema
from app.domains.planning.models import PlanningSnapshot
from app.domains.planning.simulator import simulate
from app.domains.planning.snapshot import _hash_inputs, _inputs, current_fingerprint
from app.domains.planning.validator import validate
from app.i18n import use_locale
from tests.api.routes.test_m7_planning_simulator import data, option, person
from tests.api.routes.test_m7_planning_validator import params
from tests.api.routes.test_m7_planning_validator import planning_setup as planning_setup

# Phase 5 Batch 5a retirement boundary
pytestmark = pytest.mark.legacy_write_phase5a

REQUIRED = {
    "key": "device-debug",
    "name": "设备调试",
    "minimum_level": "independent",
    "required": True,
    "levels": ["guided", "independent"],
}
OPTIONAL = {
    "key": "protocol-trace",
    "name": "协议追踪",
    "minimum_level": "independent",
    "required": False,
    "levels": ["guided", "independent", "advanced"],
}


@pytest.mark.parametrize("optional_free", [80, 79])
def test_required_capabilities_filter_and_optional_capabilities_break_ties(
    optional_free: int,
) -> None:
    snapshot = data(headcount=2)
    review = {
        "key": "design-review",
        "name": "设计评审",
        "minimum_level": None,
        "required": True,
        "levels": ["routine"],
    }
    snapshot["demand"]["extra_capabilities"] = [REQUIRED, review, OPTIONAL]
    below, unknown, basic, extra, partial = [str(UUID(int=i)) for i in range(1, 6)]
    required_levels = {"device-debug": "independent", "design-review": "routine"}
    snapshot["candidates"] = [
        {
            **person(below, remaining=100),
            "extra_levels": {**required_levels, "device-debug": "guided"},
        },
        {
            **person(unknown, remaining=100),
            "extra_levels": {**required_levels, "device-debug": None},
        },
        {
            **person(partial, remaining=100),
            "extra_levels": {"device-debug": "independent"},
        },
        {**person(basic), "extra_levels": required_levels},
        {
            **person(extra, remaining=optional_free),
            "extra_levels": {
                **required_levels,
                "protocol-trace": "advanced",
            },
        },
    ]
    options, _ = simulate(snapshot)
    direct = option(options, "direct")
    assert direct["verdict"] == "feasible"
    assert [row["employee_id"] for row in direct["params"]["assignees"]] == (
        [extra, basic] if optional_free == 80 else [basic, extra]
    )
    assert direct["summary"]["matched_extra_capabilities"] == {
        basic: ["设备调试", "设计评审"],
        extra: ["设备调试", "设计评审", "协议追踪"],
    }


@pytest.mark.parametrize(
    ("required_level", "optional_level", "verdict", "messages"),
    [
        ("guided", "independent", "infeasible", ["必需能力未达标：设备调试"]),
        (None, "independent", "insufficient_data", ["必需能力未确认：设备调试"]),
        ("independent", "guided", "feasible", ["可选能力未达标：协议追踪"]),
        ("independent", None, "feasible", ["可选能力未确认：协议追踪"]),
    ],
)
def test_validator_distinguishes_unmet_and_unconfirmed_capabilities(
    required_level: str | None,
    optional_level: str | None,
    verdict: str,
    messages: list[str],
) -> None:
    snapshot = data()
    snapshot["demand"]["extra_capabilities"] = [REQUIRED, OPTIONAL]
    employee_id = str(UUID(int=1))
    snapshot["candidates"] = [
        {
            **person(employee_id),
            "extra_levels": {
                "device-debug": required_level,
                "protocol-trace": optional_level,
            },
        }
    ]
    result = validate(snapshot, params(employee_id=employee_id))
    assert result.verdict == verdict
    assert [row["message"] for row in result.findings] == messages
    assert result.summary["conditions"] == []


def test_multi_capability_role_requires_a_published_primary_level() -> None:
    snapshot = data()
    snapshot["demand"].update(capability_name="合成交付", extra_capabilities=[REQUIRED])
    employee_id = str(UUID(int=1))
    snapshot["candidates"] = [
        {
            **person(employee_id),
            "level": None,
            "extra_levels": {"device-debug": "independent"},
        }
    ]
    assert option(simulate(snapshot)[0], "direct")["params"]["assignees"] == []
    result = validate(snapshot, params(employee_id=employee_id))
    assert result.verdict == "insufficient_data"
    assert [row["message"] for row in result.findings] == ["必需能力未确认：合成交付"]


def test_extra_capability_edit_stales_snapshot_and_preserves_visibility(
    planning_setup: tuple, db: Session, client: TestClient
) -> None:
    url, employees, auth, demand = planning_setup
    schema = get_schema(db, demand.org_id)
    db.add(
        CapabilityDefinition(
            org_id=demand.org_id,
            schema_version_id=schema.id,
            key=REQUIRED["key"],
            name=REQUIRED["name"],
            level_rubric={"levels": [{"key": level} for level in REQUIRED["levels"]]},
        )
    )
    demand.extra_capabilities = [
        {field: REQUIRED[field] for field in ("key", "required", "minimum_level")}
    ]
    db.add(demand)
    db.commit()
    create_url = f"{url}/planning/demands/{demand.id}/cases"
    response = client.post(create_url, headers=auth["b"])
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["stale"] is False
    assert result["data"]["demand"]["extra_capabilities"] == [REQUIRED]
    candidate = next(
        row
        for row in result["data"]["candidates"]
        if row["employee_id"] == str(employees["E04"].id)
    )
    assert candidate["extra_levels"] == {REQUIRED["key"]: None}
    case_url = f"{url}/planning/cases/{result['id']}"
    for viewer in ("manager", "employee", "foreign"):
        assert client.get(case_url, headers=auth[viewer]).status_code == 404
    demand.extra_capabilities = [{**demand.extra_capabilities[0], "required": False}]
    db.add(demand)
    db.commit()
    stale = client.get(case_url, headers=auth["b"])
    assert stale.status_code == 200
    assert stale.json()["stale"] is True
    assert stale.json()["data"] == result["data"]
    refreshed = client.post(create_url, headers=auth["b"])
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["stale"] is False
    assert refreshed.json()["snapshot_id"] != result["snapshot_id"]


@pytest.mark.slow
def test_missing_extra_capability_survives_locale_switch_and_legacy_snapshots(
    planning_setup: tuple, db: Session, client: TestClient
) -> None:
    url, employees, auth, demand = planning_setup
    demand.extra_capabilities = [
        {"key": "retired-capability", "required": True, "minimum_level": "independent"}
    ]
    db.add(demand)
    db.commit()

    principal = Principal.system_worker(demand.org_id)
    with use_locale("zh-CN"):
        zh_fp = current_fingerprint(db, principal, demand)
    with use_locale("en"):
        en_fp = current_fingerprint(db, principal, demand)
    assert zh_fp == en_fp

    create_url = f"{url}/planning/demands/{demand.id}/cases"
    created = client.post(
        create_url,
        headers={**auth["b"], "Accept-Language": "zh-CN"},
    )
    assert created.status_code == 200, created.text
    case = created.json()
    assert case["stale"] is False
    assert case["data"]["demand"]["extra_capabilities"][0]["name"] == "额外能力 1"

    case_url = f"{url}/planning/cases/{case['id']}"
    en_headers = {**auth["b"], "Accept-Language": "en"}
    zh_headers = {**auth["b"], "Accept-Language": "zh-CN"}

    fetched = client.get(case_url, headers=en_headers)
    assert fetched.status_code == 200, fetched.text
    assert fetched.json()["stale"] is False

    custom_body = params(
        employee_id=str(employees["E04"].id),
        start=demand.window_start,
        end=demand.window_end,
    )
    custom = client.post(f"{case_url}/options", headers=en_headers, json=custom_body)
    assert custom.status_code == 200, custom.text

    revise_url = f"{case_url}/options/{custom.json()['id']}/revise"
    revised = client.post(
        revise_url,
        headers=en_headers,
        json={"change": "allocation", "allocation_percent": 30},
    )
    assert revised.status_code == 200, revised.text

    # Simulate legacy snapshots saved before display names were decoupled from fingerprints.
    snap = db.get(PlanningSnapshot, UUID(case["snapshot_id"]))
    assert snap is not None
    for legacy_locale, read_headers in (("zh-CN", en_headers), ("en", zh_headers)):
        with use_locale(legacy_locale):
            _, _, legacy_raw, _, _, _ = _inputs(db, principal, demand)
            snap.fingerprint = _hash_inputs(legacy_raw)
        db.add(snap)
        db.commit()

        legacy_view = client.get(case_url, headers=read_headers)
        assert legacy_view.status_code == 200, legacy_view.text
        assert legacy_view.json()["stale"] is False
        assert (
            client.post(
                f"{case_url}/options", headers=read_headers, json=custom_body
            ).status_code
            == 200
        )
        assert (
            client.post(
                revise_url,
                headers=read_headers,
                json={"change": "allocation", "allocation_percent": 40},
            ).status_code
            == 200
        )

    # Real business changes still mark both legacy and current snapshots stale.
    demand.extra_capabilities = [{**demand.extra_capabilities[0], "required": False}]
    db.add(demand)
    db.commit()
    stale_view = client.get(case_url, headers=en_headers)
    assert stale_view.status_code == 200
    assert stale_view.json()["stale"] is True
    assert (
        client.post(
            f"{case_url}/options", headers=en_headers, json=custom_body
        ).status_code
        == 409
    )
    assert (
        client.post(
            revise_url,
            headers=en_headers,
            json={"change": "allocation", "allocation_percent": 40},
        ).status_code
        == 409
    )

    snap.fingerprint = zh_fp
    db.add(snap)
    db.commit()
    assert client.get(case_url, headers=en_headers).json()["stale"] is True
    assert (
        client.post(
            f"{case_url}/options", headers=en_headers, json=custom_body
        ).status_code
        == 409
    )

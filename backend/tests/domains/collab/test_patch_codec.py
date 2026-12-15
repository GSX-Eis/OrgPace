"""Spec-First pure unit tests (K1-K3) for GraphPatch JSONB codec and scope guards."""

from __future__ import annotations

import json
from datetime import date, datetime
from typing import Any
from uuid import uuid4

import pytest

from app.domains.collab.patch_codec import (
    PatchInvalid,
    decode_patch,
    encode_patch,
    extract_allow_elastic,
    extract_allow_unknown_workload,
    non_committable_op_codes,
    parse_collab_uuid,
    require_employee_uuid,
    validate_patch_scope,
)
from app.domains.scheduling_core import patch as sp
from app.domains.scheduling_core import types as st

pytestmark = pytest.mark.unit

W1 = date(2026, 12, 7)
W2 = date(2026, 12, 14)
W3 = date(2026, 12, 21)


def _work(wid: str, gid: str, **kw: Any) -> st.WorkNode:
    defaults: dict[str, Any] = {
        "work_id": wid,
        "goal_id": gid,
        "title": f"Work {wid}",
        "deliverable": "artifact",
        "window_start": W1,
        "window_end": W2,
        "required_capabilities": (
            st.CapabilityRequirement("backend_api", "routine", True),
        ),
        "work_kind": "execution",
        "parent_work_id": None,
        "headcount": 1,
        "allocation_percent": None,
    }
    return st.WorkNode(**(defaults | kw))


def _comm(cid: str, pid: str, wid: str, **kw: Any) -> st.CommitmentEdge:
    defaults: dict[str, Any] = {
        "commitment_id": cid,
        "person_id": pid,
        "work_id": wid,
        "allocation_percent": 40,
        "start_date": W1,
        "end_date": W2,
        "role_in_work": "execution",
    }
    return st.CommitmentEdge(**(defaults | kw))


def test_k1_all_10_primitives_lossless_deterministic_roundtrip() -> None:
    gid = str(uuid4())
    e1, e2 = str(uuid4()), str(uuid4())
    w1 = _work("w1", gid, work_kind="co_design", headcount=2, allocation_percent=50)
    w2 = _work("w2", gid, parent_work_id="w1", required_capabilities=())
    w3 = _work("w3", gid, window_start=W2, window_end=W3, work_kind="review_mentoring")
    wm = _work("wm", gid, window_start=W1, window_end=W3, work_kind="verification")
    r_dep = st.RelationEdge("r-dep", "work_dependency", "w2", "w3", "finish_to_start")
    r_col = st.RelationEdge(
        "r-col", "person_collaboration", e1, e2, "mentor_review", "w2"
    )
    c1 = _comm("c1", e1, "w2")
    c2 = _comm("c2", e2, "w3", allocation_percent=20, role_in_work="mentor")

    patch = sp.GraphPatch(
        ops=(
            sp.AddWork(w1),
            sp.RemoveWork("w-old"),
            sp.SplitWork("w1", (w2, w3), (r_dep, r_col), (c1,)),
            sp.MergeWorks(("w2", "w3"), wm, (r_col,), (c2,)),
            sp.ShiftWorkWindow("wm", 7, shift_commitments=False),
            sp.AddRelation(r_dep),
            sp.RemoveRelation("r-old"),
            sp.UpsertCommitment(c1),
            sp.RemoveCommitment("c-old"),
            sp.InjectRTFeedback(
                "leave", person_id=e1, week_start=W1, capacity_deduction_percent=20
            ),
            sp.InjectRTFeedback(
                "load_change", person_id=e2, week_start=W2, other_percent=30
            ),
            sp.InjectRTFeedback(
                "work_delay", work_id="wm", delay_days=7, shift_commitments=True
            ),
            sp.InjectRTFeedback("person_offboard", person_id=e2),
        )
    )

    encoded_1 = encode_patch(patch)
    encoded_2 = encode_patch(patch)
    assert json.dumps(encoded_1, sort_keys=True) == json.dumps(
        encoded_2, sort_keys=True
    )
    decoded = decode_patch(encoded_1)
    assert decoded == patch
    assert encode_patch(decoded) == encoded_1


@pytest.mark.parametrize(
    ("ops", "note"),
    [
        ((sp.RemoveWork("old"),), ""),
        ((sp.RemoveWork("old"),), "schedule adjustment"),
        ((), "planning note"),
        ((), ""),
    ],
)
def test_k1_preserves_patch_note(ops: tuple[sp.PatchOp, ...], note: str) -> None:
    patch = sp.GraphPatch(ops=ops, note=note)
    raw = json.loads(json.dumps(encode_patch(patch)))
    assert decode_patch(raw) == patch
    assert encode_patch(decode_patch(raw)) == raw


def _valid_add_work_raw() -> dict[str, Any]:
    return {
        "op": "add_work",
        "work": {
            "work_id": "w1",
            "goal_id": "g1",
            "title": "Build",
            "deliverable": "",
            "window_start": "2026-12-07",
            "window_end": "2026-12-14",
        },
    }


@pytest.mark.parametrize(
    "raw_ops",
    [
        "not-a-list",
        ["not-a-dict"],
        [{"work_id": "w1"}],
        [{"op": "unknown_op", "work_id": "w1"}],
        [{"op": "remove_work"}],
        [{"op": "remove_work", "work_id": "w1", "extra": 1}],
        [{"op": "remove_work", "work_id": ""}],
        [{"op": "shift_work_window", "work_id": "w1", "delta_days": True}],
        [
            {
                "op": "shift_work_window",
                "work_id": "w1",
                "delta_days": 7,
                "shift_commitments": 1,
            }
        ],
        [
            {
                "op": "add_work",
                "work": {**_valid_add_work_raw()["work"], "headcount": False},
            }
        ],
        [
            {
                "op": "add_work",
                "work": {**_valid_add_work_raw()["work"], "headcount": 0},
            }
        ],
        [
            {
                "op": "add_work",
                "work": {**_valid_add_work_raw()["work"], "headcount": -1},
            }
        ],
        [
            {
                "op": "split_work",
                "source_work_id": "w0",
                "new_works": [{**_valid_add_work_raw()["work"], "headcount": 0}],
            }
        ],
        [
            {
                "op": "merge_works",
                "source_work_ids": ["w0", "w1"],
                "merged_work": {**_valid_add_work_raw()["work"], "headcount": 0},
            }
        ],
        [
            {
                "op": "add_work",
                "work": {
                    **_valid_add_work_raw()["work"],
                    "window_start": datetime(2026, 12, 7, 9, 0),
                },
            }
        ],
        [
            {
                "op": "add_work",
                "work": {**_valid_add_work_raw()["work"], "window_start": "2026-02-30"},
            }
        ],
        [
            {
                "op": "add_work",
                "work": {
                    **_valid_add_work_raw()["work"],
                    "window_start": "2026-12-07T09:00:00",
                },
            }
        ],
        [
            {
                "op": "add_work",
                "work": {**_valid_add_work_raw()["work"], "work_kind": "bad_kind"},
            }
        ],
        [
            {
                "op": "add_relation",
                "relation": {
                    "relation_id": "r1",
                    "relation_type": "resource_conflict",
                    "source_id": "w1",
                    "target_id": "w2",
                    "kind": "finish_to_start",
                },
            }
        ],
        [
            {
                "op": "add_relation",
                "relation": {
                    "relation_id": "r1",
                    "relation_type": "work_dependency",
                    "source_id": "w1",
                    "target_id": "w2",
                    "kind": "co_create",
                },
            }
        ],
        [{"op": "split_work", "source_work_id": "w1", "new_works": []}],
        [
            {
                "op": "merge_works",
                "source_work_ids": ["w1"],
                "merged_work": _valid_add_work_raw()["work"],
            }
        ],
        [
            {
                "op": "upsert_commitment",
                "commitment": {
                    "commitment_id": "c1",
                    "person_id": "e1",
                    "work_id": "w1",
                    "allocation_percent": True,
                    "start_date": "2026-12-07",
                    "end_date": "2026-12-14",
                },
            }
        ],
        [{"op": "inject_rt_feedback", "kind": "unknown_feedback"}],
        [{1: "bad", "foo": "extra", "op": "remove_work", "work_id": "w1"}],
        [{"op": "add_work", "work": {**_valid_add_work_raw()["work"], 1: "bad"}}],
        [{"op": "remove_work", "work_id": "w1"}, {"op": "patch_meta", "note": "late"}],
        [{"op": "patch_meta", "note": "dup"}, {"op": "patch_meta", "note": "dup2"}],
        [{"op": "patch_meta", "note": 123}],
    ],
)
def test_k2_invalid_raw_ops_raise_422(raw_ops: Any) -> None:
    with pytest.raises(PatchInvalid) as exc_info:
        decode_patch(raw_ops)
    assert exc_info.value.status_code == 422


def test_k2_requires_work_deliverable() -> None:
    raw = _valid_add_work_raw()
    raw["work"].pop("deliverable", None)
    with pytest.raises(PatchInvalid) as exc_info:
        decode_patch([raw])
    assert exc_info.value.status_code == 422


def test_k2_invalid_encode_patch_inputs_raise_422() -> None:
    gid = str(uuid4())
    for bad in (
        "not-a-patch",
        sp.GraphPatch(ops=(), note=123),  # type: ignore[arg-type]
        sp.GraphPatch(ops=(object(),)),  # type: ignore[arg-type]
        sp.GraphPatch(ops=(sp.ShiftWorkWindow("w1", delta_days=True),)),  # type: ignore[arg-type]
        sp.GraphPatch(
            ops=(
                sp.AddWork(_work("w1", gid, window_start=datetime(2026, 12, 7, 9, 0))),
            )
        ),
        sp.GraphPatch(ops=(sp.SplitWork("w1", ()),)),
        sp.GraphPatch(ops=(sp.MergeWorks(("w1",), _work("wm", gid)),)),
        sp.GraphPatch(ops=(sp.AddWork(_work("w1", gid, headcount=0)),)),
        sp.GraphPatch(ops=(sp.AddWork(_work("w1", gid, headcount=-1)),)),
    ):
        with pytest.raises(PatchInvalid) as exc_info:
            encode_patch(bad)  # type: ignore[arg-type]
        assert exc_info.value.status_code == 422


@pytest.mark.parametrize("pct", [None, 1, 100])
def test_k2_work_allocation_percent_valid_roundtrip(pct: int | None) -> None:
    gid = str(uuid4())
    patch = sp.GraphPatch(ops=(sp.AddWork(_work("w1", gid, allocation_percent=pct)),))
    raw = json.loads(json.dumps(encode_patch(patch)))
    assert decode_patch(raw) == patch


@pytest.mark.parametrize("op_kind", ["add_work", "split_work", "merge_works"])
@pytest.mark.parametrize("pct", [-1, 0, 101])
def test_k2_work_allocation_percent_out_of_range_raises_422(
    op_kind: str, pct: int
) -> None:
    gid = str(uuid4())
    work = _work("w1", gid, allocation_percent=pct)
    raw_work = {**_valid_add_work_raw()["work"], "allocation_percent": pct}
    if op_kind == "add_work":
        patch_op: sp.PatchOp = sp.AddWork(work)
        raw_op: dict[str, Any] = {"op": "add_work", "work": raw_work}
    elif op_kind == "split_work":
        patch_op = sp.SplitWork("w0", (work,))
        raw_op = {"op": "split_work", "source_work_id": "w0", "new_works": [raw_work]}
    else:
        patch_op = sp.MergeWorks(("w0", "w1"), work)
        raw_op = {
            "op": "merge_works",
            "source_work_ids": ["w0", "w1"],
            "merged_work": raw_work,
        }
    with pytest.raises(PatchInvalid) as enc_exc:
        encode_patch(sp.GraphPatch(ops=(patch_op,)))
    assert enc_exc.value.status_code == 422
    with pytest.raises(PatchInvalid) as dec_exc:
        decode_patch([raw_op])
    assert dec_exc.value.status_code == 422


def test_k4_non_committable_op_codes() -> None:
    gid = str(uuid4())
    e1, e2 = str(uuid4()), str(uuid4())
    committable = sp.GraphPatch(
        ops=(
            sp.AddWork(_work("w1", gid)),
            sp.ShiftWorkWindow("w1", 7),
            sp.InjectRTFeedback("work_delay", work_id="w1", delay_days=7),
        )
    )
    assert non_committable_op_codes(committable) == ()

    sandbox_only = sp.GraphPatch(
        ops=(
            sp.InjectRTFeedback(
                "leave", person_id=e1, week_start=W1, capacity_deduction_percent=20
            ),
            sp.InjectRTFeedback(
                "load_change", person_id=e2, week_start=W2, other_percent=40
            ),
            sp.InjectRTFeedback(
                "leave", person_id=e2, week_start=W2, capacity_deduction_percent=10
            ),
            sp.InjectRTFeedback("person_offboard", person_id=e2),
            sp.InjectRTFeedback("work_delay", work_id="w1", delay_days=3),
        )
    )
    assert non_committable_op_codes(sandbox_only) == (
        "rt_feedback_leave",
        "rt_feedback_load_change",
        "rt_feedback_person_offboard",
    )


def test_k3_scope_and_hold_id_guards() -> None:
    g1, g2 = uuid4(), uuid4()
    e1, cid, pid = uuid4(), uuid4(), uuid4()
    hold_id = f"{cid}::hold::{pid}::2026-12-07"

    assert parse_collab_uuid(str(cid)) == cid
    assert parse_collab_uuid("temp-work-alias") is None
    assert require_employee_uuid(str(e1)) == e1

    for bad_emp in ("temp-alias", hold_id):
        with pytest.raises(PatchInvalid) as exc_info:
            require_employee_uuid(bad_emp)
        assert exc_info.value.status_code == 422

    with pytest.raises(PatchInvalid) as exc_info:
        parse_collab_uuid(hold_id)
    assert exc_info.value.status_code == 422

    # Valid scope passes
    valid_patch = sp.GraphPatch(
        ops=(
            sp.AddWork(_work("temp-w1", str(g1))),
            sp.UpsertCommitment(_comm(str(cid), str(e1), "temp-w1")),
        )
    )
    validate_patch_scope(g1, valid_patch)

    # Cross-goal AddWork / SplitWork / MergeWorks and ::hold:: commitment IDs fail with 422
    bad_patches = (
        sp.GraphPatch(ops=(sp.AddWork(_work("w1", str(g2))),)),
        sp.GraphPatch(ops=(sp.SplitWork("w0", (_work("w1", str(g2)),)),)),
        sp.GraphPatch(ops=(sp.MergeWorks(("w0", "w1"), _work("wm", str(g2))),)),
        sp.GraphPatch(ops=(sp.UpsertCommitment(_comm(hold_id, str(e1), "w1")),)),
        sp.GraphPatch(ops=(sp.RemoveCommitment(hold_id),)),
        sp.GraphPatch(
            ops=(
                sp.SplitWork(
                    "w0", (_work("w1", str(g1)),), (), (_comm(hold_id, str(e1), "w1"),)
                ),
            )
        ),
        sp.GraphPatch(
            ops=(
                sp.MergeWorks(
                    ("w0", "w1"),
                    _work("wm", str(g1)),
                    (),
                    (_comm(hold_id, str(e1), "w1"),),
                ),
            )
        ),
    )
    for bad in bad_patches:
        with pytest.raises(PatchInvalid) as exc_info:
            validate_patch_scope(g1, bad)
        assert exc_info.value.status_code == 422


@pytest.mark.parametrize(
    "note,el", [("", False), ("", True), ("p", False), ("p", True)]
)
def test_cb7_allow_elastic_patch_meta_roundtrip(note: str, el: bool) -> None:
    patch = sp.GraphPatch(ops=(sp.RemoveWork("w-old"),), note=note)
    enc = encode_patch(patch, allow_elastic=el)
    assert extract_allow_elastic(enc) is el and decode_patch(enc) == patch
    if not note and not el:
        assert enc == [{"op": "remove_work", "work_id": "w-old"}]


def test_cb7_and_cb4_codec_validation_edges() -> None:
    assert not extract_allow_elastic("bad")
    assert not extract_allow_elastic([{"op": "patch_meta", "allow_elastic": "yes"}])
    enc_unk = encode_patch(
        sp.GraphPatch(ops=(sp.RemoveWork("w-old"),)), allow_unknown_workload=True
    )
    assert extract_allow_unknown_workload(enc_unk) is True
    assert extract_allow_unknown_workload("bad") is False
    assert decode_patch(enc_unk) == sp.GraphPatch(ops=(sp.RemoveWork("w-old"),))
    for bad in (
        [{"op": "patch_meta"}],
        [{"op": "patch_meta", "allow_elastic": "true"}],
        [{"op": "remove_work", "work_id": "w1", "extra": 1}],
    ):
        with pytest.raises(PatchInvalid):
            decode_patch(bad)
    eid, wid, cid = str(uuid4()), str(uuid4()), str(uuid4())
    up = sp.UpsertCommitment(_comm(cid, eid, wid))
    op0 = encode_patch(sp.GraphPatch(ops=(up,)))[0]
    cm = op0["commitment"]
    assert isinstance(cm, dict)
    cm |= {"person_name": "A", "work_title": "W"}
    sw = {"op": "shift_work_window", "work_id": wid, "delta_days": 7, "work_title": "W"}
    dec = decode_patch([op0, sw])
    enc_s = str(encode_patch(dec))
    assert "person_name" not in enc_s and "work_title" not in enc_s and dec.ops[0] == up


def _aw(**kw: Any) -> dict[str, Any]:
    return {"op": "add_work", "work": {**_valid_add_work_raw()["work"], **kw}}


@pytest.mark.parametrize(
    ("raw_ops", "tokens"),
    [
        (
            [{"op": "add_work", "work": {"work_id": "w1", "goal_id": "g1"}}],
            ("ops[0](add_work)", "deliverable"),
        ),
        (
            [{"op": "remove_work", "work_id": "w1", "绝密员工张三": "secret"}],
            ("ops[0](remove_work)", "extra_count=1", "allowed="),
        ),
        ([_aw(work_kind="绝密工种张三")], ("ops[0](add_work)", "execution")),
        ([_aw(window_start="非日期李四")], ("ops[0](add_work)", "YYYY-MM-DD")),
        ([_aw(window_start="2026-W49-4")], ("ops[0](add_work)", "YYYY-MM-DD")),
        ([{"op": "秘密操作王五", "work_id": "w1"}], ("ops[0]", "add_work")),
        (
            [{"op": "remove_work", "work_id": "w1"}, {"op": "patch_meta", "note": "n"}],
            ("ops[1](patch_meta)", "first"),
        ),
    ],
)
def test_k2_patch_invalid_diagnostics_redact_raw_values(
    raw_ops: Any, tokens: tuple[str, ...]
) -> None:
    with pytest.raises(PatchInvalid) as exc_info:
        decode_patch(raw_ops)
    assert exc_info.value.status_code == 422
    detail = str(exc_info.value.detail)
    assert all(tok in detail for tok in tokens)
    assert all(
        s not in detail for s in ("张三", "李四", "王五", "secret", "秘密操作", "绝密")
    )


def test_nere2712_is_hold_flag_is_runtime_only_for_codec_and_fingerprint() -> None:
    from dataclasses import replace

    from app.domains.collab.graph_store import compute_graph_fingerprint

    edge = _comm("c1", "p1", "w1")
    held = replace(edge, is_hold=True)
    ops = encode_patch(sp.GraphPatch((sp.UpsertCommitment(held),)))
    assert "is_hold" not in json.dumps(ops)
    assert decode_patch(ops).ops[0].commitment.is_hold is False  # type: ignore[union-attr]
    g = lambda e: st.WorldGraph(commitments=(e,))  # noqa: E731
    assert compute_graph_fingerprint(g(edge)) == compute_graph_fingerprint(g(held))

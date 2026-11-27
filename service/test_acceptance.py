"""Week 18 验收判定 — 单元测试（证据分级 / 不得空口通过）。"""

from __future__ import annotations

import pytest

from .acceptance import (
    AcceptanceItem,
    AcceptanceStatus,
    EvidenceLevel,
    FinalVerdict,
    build_report,
)


def item(ok=True, level=EvidenceLevel.AUTOMATED_TEST, device=False, evidence="log") -> AcceptanceItem:
    return AcceptanceItem(
        item_id="A1",
        requirement="多源观测状态页可运行",
        evidence_level=level,
        status=AcceptanceStatus.PASS if ok else AcceptanceStatus.NOT_VERIFIED,
        evidence=evidence,
        requires_real_device=device,
    )


# ------------------------------------------------------------ 条目校验


def test_pass_requires_evidence_level():
    with pytest.raises(ValueError, match="证据等级"):
        AcceptanceItem(
            item_id="A1", requirement="x",
            evidence_level=EvidenceLevel.NONE,
            status=AcceptanceStatus.PASS, evidence="y",
        )


def test_pass_requires_evidence_text():
    with pytest.raises(ValueError, match="可核实证据"):
        AcceptanceItem(
            item_id="A1", requirement="x",
            evidence_level=EvidenceLevel.VIDEO,
            status=AcceptanceStatus.PASS, evidence="  ",
        )


@pytest.mark.parametrize("weak", [EvidenceLevel.SIMULATION, EvidenceLevel.VIDEO, EvidenceLevel.AUTOMATED_TEST])
def test_device_capability_rejects_weak_evidence(weak):
    with pytest.raises(ValueError, match="real_device"):
        AcceptanceItem(
            item_id="A1", requirement="目标端推理", evidence_level=weak,
            status=AcceptanceStatus.PASS, evidence="y", requires_real_device=True,
        )


def test_device_capability_accepts_real_device_evidence():
    it = AcceptanceItem(
        item_id="A1", requirement="目标端推理",
        evidence_level=EvidenceLevel.REAL_DEVICE,
        status=AcceptanceStatus.PASS, evidence="COM 日志 2026-11-28",
        requires_real_device=True,
    )
    assert it.passed


def test_item_id_and_requirement_required():
    with pytest.raises(ValueError, match="编号与要求"):
        AcceptanceItem(item_id="", requirement="x")


# ------------------------------------------------------------ 结论判定


def test_partial_when_any_unverified():
    rep = build_report(
        course_version="V2.1", generated_at="2026-11-28",
        items=[item(),
               AcceptanceItem(
                   item_id="A2", requirement="真实设备复验",
                   status=AcceptanceStatus.NOT_VERIFIED,
               )],
    )
    assert rep.verdict() is FinalVerdict.PARTIALLY_ACCEPTED


def test_not_accepted_when_failed():
    rep = build_report(
        course_version="V2.1", generated_at="t",
        items=[
            item(),
            AcceptanceItem(
                item_id="A2", requirement="x", status=AcceptanceStatus.FAIL,
                evidence_level=EvidenceLevel.AUTOMATED_TEST, evidence="1 failed",
            ),
        ],
    )
    assert rep.verdict() is FinalVerdict.NOT_ACCEPTED


def test_all_pass_without_signer_is_only_partial():
    rep = build_report(
        course_version="V2.1", generated_at="t", items=[item()], signer=None
    )
    assert rep.verdict() is FinalVerdict.PARTIALLY_ACCEPTED


def test_all_pass_with_signer_is_fully_accepted():
    rep = build_report(
        course_version="V2.1", generated_at="t", items=[item()], signer="用户"
    )
    assert rep.verdict() is FinalVerdict.FULLY_ACCEPTED


def test_unresolved_blocks_full_acceptance():
    rep = build_report(
        course_version="V2.1", generated_at="t", items=[item()], signer="用户",
        unresolved=["第二轮任务测试未执行"],
    )
    assert rep.verdict() is FinalVerdict.PARTIALLY_ACCEPTED


def test_empty_report_not_accepted():
    rep = build_report(course_version="V2.1", generated_at="t", items=[])
    assert rep.verdict() is FinalVerdict.NOT_ACCEPTED


def test_duplicate_item_id_rejected():
    rep = build_report(course_version="V2.1", generated_at="t", items=[item()])
    with pytest.raises(ValueError, match="重复"):
        rep.add(item())


def test_not_applicable_excluded_from_applicable():
    rep = build_report(
        course_version="V2.1", generated_at="t",
        items=[
            item(),
            AcceptanceItem(
                item_id="A2", requirement="不适用项",
                status=AcceptanceStatus.NOT_APPLICABLE,
            ),
        ],
        signer="用户",
    )
    assert rep.verdict() is FinalVerdict.FULLY_ACCEPTED


def test_to_dict_reports_counts_and_note():
    rep = build_report(course_version="V2.1", generated_at="t", items=[item()])
    d = rep.to_dict()
    assert d["counts"]["pass"] == 1
    assert d["fully_accepted"] is False
    assert "不得代替用户签署" in d["note"]


def test_failed_and_not_verified_listing():
    rep = build_report(
        course_version="V2.1", generated_at="t",
        items=[
            AcceptanceItem(item_id="A1", requirement="x", status=AcceptanceStatus.FAIL),
            AcceptanceItem(item_id="A2", requirement="y"),
        ],
    )
    assert [i.item_id for i in rep.failed_items()] == ["A1"]
    assert [i.item_id for i in rep.not_verified_items()] == ["A2"]
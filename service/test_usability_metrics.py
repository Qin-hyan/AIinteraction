"""Week 16 体验指标 — 单元测试（含防造假与样本局限）。"""

from __future__ import annotations

import pytest

from .usability_metrics import (
    SAMPLE_CAVEAT,
    ParticipantKind,
    TaskOutcome,
    RunRecord,
    compare_rounds,
    compute_metrics,
)


def rec(pid="P1", task="t1", ok=True, version="v1", **kw) -> RunRecord:
    return RunRecord(
        participant_id=pid,
        build_version=version,
        task=task,
        outcome=TaskOutcome.SUCCESS if ok else TaskOutcome.FAIL,
        **kw,
    )


# ------------------------------------------------------------ 记录校验


def test_participant_id_required():
    with pytest.raises(ValueError, match="匿名编号"):
        RunRecord(participant_id="  ", build_version="v1", task="t", outcome=TaskOutcome.SUCCESS)


def test_build_version_required():
    with pytest.raises(ValueError, match="构建版本"):
        RunRecord(participant_id="P1", build_version="", task="t", outcome=TaskOutcome.SUCCESS)


def test_negative_duration_rejected():
    with pytest.raises(ValueError, match="duration_ms"):
        rec(duration_ms=-1)


def test_negative_help_count_rejected():
    with pytest.raises(ValueError, match="help_count"):
        rec(help_count=-1)


# ------------------------------------------------------------ 指标


def test_empty_records_give_none_not_zero():
    m = compute_metrics([])
    assert m["n"] == 0
    assert m["completion_rate"] is None
    assert "未计算任何比率" in m["note"]


def test_completion_rate():
    m = compute_metrics([rec("P1", ok=True), rec("P2", ok=False)])
    assert m["n"] == 2
    assert m["completion_rate"] == 0.5


def test_failures_are_preserved():
    m = compute_metrics([rec("P1", ok=True), rec("P2", ok=False, notes="找不到按钮")])
    assert len(m["failures"]) == 1
    assert m["failures"][0]["participant_id"] == "P2"
    assert m["failures"][0]["notes"] == "找不到按钮"


def test_state_understanding_rate():
    m = compute_metrics([
        rec("P1", misunderstood=False),
        rec("P2", misunderstood=True),
    ])
    assert m["state_understanding_rate"] == 0.5


def test_recovery_rate_uses_only_known():
    m = compute_metrics([
        rec("P1", recovered=True),
        rec("P2", recovered=False),
        rec("P3", recovered=None),
    ])
    assert m["recovery_denominator"] == 2
    assert m["recovery_rate"] == 0.5


def test_recovery_rate_none_when_no_known():
    m = compute_metrics([rec("P1", recovered=None)])
    assert m["recovery_rate"] is None


def test_mean_help_and_duration():
    m = compute_metrics([rec("P1", duration_ms=1000, help_count=2), rec("P2", duration_ms=3000, help_count=0)])
    assert m["mean_duration_ms"] == 2000.0
    assert m["mean_help_count"] == 1.0


def test_small_sample_flagged():
    m = compute_metrics([rec("P1"), rec("P2")])
    assert m["small_sample"] is True
    assert m["caveat"] == SAMPLE_CAVEAT


def test_large_sample_no_caveat():
    recs = [rec(f"P{i}") for i in range(5)]
    m = compute_metrics(recs)
    assert m["small_sample"] is False
    assert m["caveat"] == ""


def test_by_kind_separates_peer_and_self():
    m = compute_metrics([
        rec("P1", kind=ParticipantKind.PEER, ok=True),
        rec("P2", kind=ParticipantKind.SELF, ok=False),
    ])
    assert m["by_kind"]["peer"]["completion_rate"] == 1.0
    assert m["by_kind"]["self"]["completion_rate"] == 0.0


# ------------------------------------------------------------ 两轮对照


def test_compare_rounds_delta():
    r1 = [rec("P1", ok=False, version="v1"), rec("P2", ok=False, version="v1")]
    r2 = [rec("P1", ok=True, version="v2"), rec("P2", ok=True, version="v2")]
    c = compare_rounds(r1, r2)
    assert c["completion_rate_delta"] == 1.0
    assert c["common_tasks"] == ["t1"]
    assert c["comparable"] is True


def test_same_build_warns_not_attributable():
    r1 = [rec("P1", ok=False, version="v1")]
    r2 = [rec("P1", ok=True, version="v1")]
    c = compare_rounds(r1, r2)
    assert c["same_build"] is True
    assert "无法归因" in c["warning"]


def test_no_common_task_warns():
    r1 = [rec("P1", task="a", version="v1")]
    r2 = [rec("P1", task="b", version="v2")]
    c = compare_rounds(r1, r2)
    assert c["common_tasks"] == []
    assert "不可直接比较" in c["warning"]


def test_compare_includes_caveat():
    c = compare_rounds([rec("P1", version="v1")], [rec("P1", version="v2")])
    assert c["caveat"] == SAMPLE_CAVEAT
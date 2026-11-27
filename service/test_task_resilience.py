"""Week 15 重复/迟到/过期任务 — 单元测试。"""

from __future__ import annotations

import pytest

from .task_resilience import (
    FailureStage,
    TaskLedger,
    TaskState,
    dedupe_events,
    order_by_observation_time,
)


def ledger() -> TaskLedger:
    return TaskLedger()


# ------------------------------------------------------------ 去重


def test_submit_is_idempotent():
    l = ledger()
    a, created_a = l.submit("r1", now_ms=0)
    b, created_b = l.submit("r1", now_ms=1)
    assert created_a is True and created_b is False
    assert a.request_id == b.request_id
    assert len(l.all()) == 1


def test_dedupe_events_keeps_first():
    evs = [{"event_id": "e1", "v": 1}, {"event_id": "e1", "v": 2}, {"event_id": "e2"}]
    out = dedupe_events(evs)
    assert len(out) == 2
    assert out[0]["v"] == 1


def test_dedupe_events_without_key_kept():
    out = dedupe_events([{"v": 1}, {"v": 2}])
    assert len(out) == 2


# ------------------------------------------------------------ 取消优先级


def test_cancel_prevents_late_completion():
    l = ledger()
    l.submit("r1", now_ms=0)
    l.cancel("r1", now_ms=10)
    rec, accepted = l.complete("r1", now_ms=20, observed_at_ms=15)
    assert accepted is False
    assert rec.state is TaskState.CANCELLED
    assert l.late_results()[0]["rejected_because"] == "cancelled"


def test_cancelled_task_never_resurrects():
    l = ledger()
    l.submit("r1", now_ms=0)
    l.cancel("r1", now_ms=10)
    for i in range(5):
        l.complete("r1", now_ms=20 + i)
    assert l.get("r1").state is TaskState.CANCELLED
    assert len(l.late_results()) == 5


def test_cancel_after_complete_does_not_rewrite_result():
    l = ledger()
    l.submit("r1", now_ms=0)
    l.complete("r1", now_ms=10)
    rec = l.cancel("r1", now_ms=20)
    assert rec.state is TaskState.COMPLETED


# ------------------------------------------------------------ 过期


def test_sweep_expired_marks_only_unfinished():
    l = ledger()
    l.submit("r1", now_ms=0, expires_at_ms=100)
    l.submit("r2", now_ms=0, expires_at_ms=100)
    l.complete("r2", now_ms=50)
    expired = l.sweep_expired(now_ms=200)
    assert expired == ["r1"]
    assert l.get("r1").state is TaskState.EXPIRED
    assert l.get("r2").state is TaskState.COMPLETED


def test_expired_task_cannot_complete():
    l = ledger()
    l.submit("r1", now_ms=0, expires_at_ms=100)
    l.sweep_expired(now_ms=200)
    rec, accepted = l.complete("r1", now_ms=300)
    assert accepted is False
    assert rec.state is TaskState.EXPIRED


def test_expired_error_code_is_explicit():
    l = ledger()
    l.submit("r1", now_ms=0, expires_at_ms=10)
    l.sweep_expired(now_ms=100)
    assert l.get("r1").error == "command_expired"


# ------------------------------------------------------------ 故障定位


def test_timeout_is_distinct_from_failure():
    l = ledger()
    l.submit("r1", now_ms=0)
    l.mark_timeout("r1", now_ms=1_000)
    rec = l.get("r1")
    assert rec.state is TaskState.TIMEOUT
    assert rec.failure_stage is FailureStage.UPLOAD
    assert rec.error is None


def test_failure_records_stage():
    l = ledger()
    l.submit("r1", now_ms=0)
    l.fail("r1", stage=FailureStage.DEVICE_RECEIVE, error="device_busy")
    rec = l.get("r1")
    assert rec.state is TaskState.FAILED
    assert rec.failure_stage is FailureStage.DEVICE_RECEIVE
    assert rec.error == "device_busy"


def test_timeout_does_not_override_completed():
    l = ledger()
    l.submit("r1", now_ms=0)
    l.complete("r1", now_ms=10)
    l.mark_timeout("r1", now_ms=20)
    assert l.get("r1").state is TaskState.COMPLETED


def test_unknown_request_raises():
    with pytest.raises(KeyError):
        ledger().complete("nope", now_ms=0)


# ------------------------------------------------------------ 乱序


def test_out_of_order_sorted_by_observation_time():
    recs = [
        {"id": "a", "observed_at_ms": 300},
        {"id": "b", "observed_at_ms": 100},
        {"id": "c", "observed_at_ms": 200},
    ]
    out = order_by_observation_time(recs)
    assert [r["id"] for r in out] == ["b", "c", "a"]


def test_missing_observation_time_sorts_last():
    recs = [{"id": "a"}, {"id": "b", "observed_at_ms": 5}]
    out = order_by_observation_time(recs)
    assert [r["id"] for r in out] == ["b", "a"]


def test_summary_shape():
    l = ledger()
    l.submit("r1", now_ms=0)
    l.cancel("r1", now_ms=10)
    s = l.summary()
    assert s["total"] == 1
    assert s["by_state"]["cancelled"] == 1
    assert s["cancelled_ids"] == ["r1"]
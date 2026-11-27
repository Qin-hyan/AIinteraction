"""Week 14 离线补传 — 单元测试（离线/恢复/队列满/过期命令）。"""

from __future__ import annotations

import pytest

from .offline_queue import (
    CommandExpired,
    DeliveryState,
    OfflineQueue,
    QueuedCommand,
    QueuedObservation,
    execute_command,
)


def obs(rid: str, observed=1_000, received=2_000) -> QueuedObservation:
    return QueuedObservation(
        record_id=rid,
        observed_at_ms=observed,
        received_at_ms=received,
        payload={"accel_x": 1},
    )


# ------------------------------------------------------------ 离线语义


def test_offline_marks_pending_not_received():
    q = OfflineQueue()
    q.enqueue(obs("r1"))
    r = q.flush(now_ms=3_000, online=False)
    assert r["sent"] == 0 and r["pending"] == 1
    assert q.items()[0].state is DeliveryState.PENDING_SEND
    assert q.items()[0].sent_at_ms is None


def test_local_saved_never_reported_as_received():
    q = OfflineQueue()
    q.enqueue(obs("r1"))
    st = q.user_status(online=False)
    assert st["received"] == 0
    assert st["local_saved"] == 1
    assert "本地保存不代表远端已收到" in st["caveat"]


def test_reconnect_sends_and_marks_received():
    q = OfflineQueue()
    q.enqueue(obs("r1"))
    q.flush(now_ms=3_000, online=False)
    r = q.flush(now_ms=9_000, online=True)
    assert r["sent"] == 1
    item = q.items()[0]
    assert item.state is DeliveryState.RECEIVED
    assert item.sent_at_ms == 9_000


def test_backfill_keeps_original_observation_time():
    q = OfflineQueue()
    q.enqueue(obs("r1", observed=1_000))
    q.flush(now_ms=9_000, online=True)
    item = q.items()[0]
    assert item.observed_at_ms == 1_000      # 原始时间不变
    assert item.sent_at_ms == 9_000
    assert item.is_backfill is True          # 补传，不是实时


def test_backfill_not_marked_live():
    q = OfflineQueue()
    q.enqueue(obs("r1", observed=1_000))
    q.flush(now_ms=9_000, online=True)
    assert q.items()[0].to_dict()["is_backfill"] is True


# ------------------------------------------------------------ 传输失败


def test_transport_failure_marks_failed_with_reason():
    q = OfflineQueue(transport=lambda i: False)
    q.enqueue(obs("r1"))
    r = q.flush(now_ms=1_000, online=True)
    assert r["failed"] == 1
    assert q.items()[0].state is DeliveryState.FAILED
    assert q.items()[0].last_error


def test_transport_exception_does_not_abort_queue():
    def boom(_):
        raise TimeoutError("net")

    q = OfflineQueue(transport=boom)
    q.enqueue(obs("r1"))
    q.enqueue(obs("r2"))
    r = q.flush(now_ms=1_000, online=True)
    assert r["failed"] == 2
    assert q.items()[0].last_error == "TimeoutError"


def test_retry_after_failure_succeeds():
    state = {"ok": False}
    q = OfflineQueue(transport=lambda i: state["ok"])
    q.enqueue(obs("r1"))
    q.flush(now_ms=1_000, online=True)
    assert q.items()[0].state is DeliveryState.FAILED
    state["ok"] = True
    q.flush(now_ms=2_000, online=True)
    assert q.items()[0].state is DeliveryState.RECEIVED
    assert q.items()[0].attempts == 2


# ------------------------------------------------------------ 队列满


def test_queue_full_drops_oldest_and_records_it():
    q = OfflineQueue(capacity=2)
    q.enqueue(obs("r1"))
    q.enqueue(obs("r2"))
    q.enqueue(obs("r3"))
    assert len(q.items()) == 2
    assert [i.record_id for i in q.items()] == ["r2", "r3"]
    dropped = q.dropped()
    assert len(dropped) == 1
    assert dropped[0]["record_id"] == "r1"
    assert dropped[0]["reason"] == "queue_full"


def test_dropped_is_surfaced_not_silent():
    q = OfflineQueue(capacity=1)
    q.enqueue(obs("r1"))
    q.enqueue(obs("r2"))
    st = q.user_status(online=False)
    assert st["dropped"] == 1
    assert "已丢弃 1 条" in st["message"]


def test_invalid_capacity_rejected():
    with pytest.raises(ValueError):
        OfflineQueue(capacity=0)


# ------------------------------------------------------------ 命令有效期


def test_expired_command_refused():
    cmd = QueuedCommand(
        command_id="c1", issued_at_ms=0, expires_at_ms=1_000, action="capture", params={}
    )
    with pytest.raises(CommandExpired, match="过期"):
        execute_command(cmd, now_ms=1_000)


def test_valid_command_executes():
    cmd = QueuedCommand(
        command_id="c1", issued_at_ms=0, expires_at_ms=9_000, action="capture", params={}
    )
    out = execute_command(cmd, now_ms=1_000)
    assert out["executed"] is True


def test_expiry_message_does_not_claim_device_fault():
    cmd = QueuedCommand(
        command_id="c1", issued_at_ms=0, expires_at_ms=10, action="capture", params={}
    )
    with pytest.raises(CommandExpired) as exc:
        execute_command(cmd, now_ms=100)
    assert "不等于设备故障" in str(exc.value)


# ------------------------------------------------------------ 汇总


def test_counts_include_all_states():
    q = OfflineQueue()
    q.enqueue(obs("r1"))
    c = q.counts()
    assert c["local_saved"] == 1
    assert c["received"] == 0
    assert set(c) >= {"local_saved", "pending_send", "received", "failed", "dropped"}


def test_user_status_message_counts():
    q = OfflineQueue()
    q.enqueue(obs("r1"))
    q.enqueue(obs("r2"))
    q.flush(now_ms=1_000, online=True)
    st = q.user_status(online=True)
    assert st["received"] == 2
    assert "远端已接收 2 条" in st["message"]
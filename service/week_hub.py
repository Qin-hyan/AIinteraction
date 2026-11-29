"""Week Hub —— 把 W12/W14/W15 的可操作能力集中成一处状态，供单一工作台调用。

设计原则：
- 只做**显式状态与显式操作**，不假装在线学习；
- 所有操作必须能在响应里看到「前 → 后」，便于工作台展示；
- 无数据时如实返回空/None，不编造比例。
"""

from __future__ import annotations

from typing import Any, Optional

try:
    from .reminder_prefs import (
        DEFAULT_IGNORE_COOLDOWN_MS,
        DEFAULT_SNOOZE_MS,
        FeedbackAction,
        PreferenceStore,
        ReminderGate,
    )
    from .offline_queue import (
        DeliveryState,
        OfflineQueue,
        QueuedObservation,
    )
    from .task_resilience import FailureStage, TaskLedger, TaskState
except ImportError:  # pragma: no cover
    from reminder_prefs import (  # type: ignore[no-redef]
        DEFAULT_IGNORE_COOLDOWN_MS,
        DEFAULT_SNOOZE_MS,
        FeedbackAction,
        PreferenceStore,
        ReminderGate,
    )
    from offline_queue import (  # type: ignore[no-redef]
        DeliveryState,
        OfflineQueue,
        QueuedObservation,
    )
    from task_resilience import FailureStage, TaskLedger, TaskState  # type: ignore[no-redef]

__all__ = ["WeekHub"]


class WeekHub:
    """一个进程内的状态容器：提醒偏好 + 补传队列 + 任务账本。"""

    def __init__(self, queue_capacity: int = 5) -> None:
        self.store = PreferenceStore()
        self.gate = ReminderGate(self.store)
        self.queue = OfflineQueue(capacity=queue_capacity, transport=lambda item: True)
        self.ledger = TaskLedger()
        self._seq = 0

    # ------------------------------------------------------------------ W12

    def prefs_state(self) -> dict[str, Any]:
        return {
            "version": self.store.version,
            "prefs": self.store.all(),
            "stats": self.store.stats(),
            "history": [h.to_dict() for h in self.store.history][-10:],
            "note": "显式规则与偏好，不做在线学习；保存反馈不等于模型能力提升。",
        }

    def prefs_action(self, body: dict[str, Any], now_ms: int) -> dict[str, Any]:
        action = str(body.get("action") or "").strip()
        source = str(body.get("source") or "").strip()
        reason = str(body.get("reason") or "").strip()
        if not action or not source or not reason:
            raise ValueError("action / source / reason 均必填")
        try:
            act = FeedbackAction(action)
        except ValueError as exc:
            raise ValueError(f"未知 action: {action}") from exc

        before = self.store.get(source, reason).to_dict()
        snap = self.store.apply(
            act,
            source=source,
            reason=reason,
            now_ms=now_ms,
            ignore_cooldown_ms=int(body.get("ignore_cooldown_ms") or DEFAULT_IGNORE_COOLDOWN_MS),
            snooze_ms=int(body.get("snooze_ms") or DEFAULT_SNOOZE_MS),
        )
        after = self.store.get(source, reason).to_dict()
        return {
            "action": act.value,
            "version": snap.version,
            "before": before,
            "after": after,
        }

    def prefs_rollback(self, body: dict[str, Any]) -> dict[str, Any]:
        try:
            version = int(body.get("version"))
        except (TypeError, ValueError) as exc:
            raise ValueError("version 必填且为整数") from exc
        try:
            snap = self.store.rollback(version)
        except KeyError as exc:
            raise ValueError(str(exc)) from exc
        return {"rolled_back_to": snap.version, "prefs": self.store.all()}

    def prefs_check(self, body: dict[str, Any], now_ms: int) -> dict[str, Any]:
        """模拟一次提醒判定，便于工作台演示去重/冷却。"""
        event_id = str(body.get("event_id") or "").strip()
        source = str(body.get("source") or "").strip()
        reason = str(body.get("reason") or "").strip()
        if not event_id or not source or not reason:
            raise ValueError("event_id / source / reason 均必填")
        d = self.gate.evaluate(event_id=event_id, source=source, reason=reason, now_ms=now_ms)
        return d.to_dict()

    # ------------------------------------------------------------------ W14

    def queue_state(self, online: bool) -> dict[str, Any]:
        return {
            "counts": self.queue.counts(),
            "user_status": self.queue.user_status(online=online),
            "items": [i.to_dict() for i in self.queue.items()],
            "dropped": list(self.queue.dropped()),
            "capacity": self.queue.capacity,
        }

    def queue_enqueue(self, body: dict[str, Any], now_ms: int) -> dict[str, Any]:
        count = max(1, min(int(body.get("count") or 1), 20))
        observed = body.get("observed_at_ms")
        added = []
        for _ in range(count):
            self._seq += 1
            rid = f"obs-{now_ms}-{self._seq:04d}"
            o = QueuedObservation(
                record_id=rid,
                observed_at_ms=int(observed) if observed is not None else now_ms,
                received_at_ms=now_ms,
                payload={"accel_x": 1},
            )
            self.queue.enqueue(o)
            added.append(rid)
        return {"added": added, "counts": self.queue.counts()}

    def queue_flush(self, body: dict[str, Any], now_ms: int) -> dict[str, Any]:
        online = bool(body.get("online"))
        return self.queue.flush(now_ms=now_ms, online=online)

    # ------------------------------------------------------------------ W15

    def tasks_state(self) -> dict[str, Any]:
        return {
            "summary": self.ledger.summary(),
            "tasks": [r.to_dict() for r in self.ledger.all()],
            "late_results": list(self.ledger.late_results()),
        }

    def task_submit(self, body: dict[str, Any], now_ms: int) -> dict[str, Any]:
        rid = str(body.get("request_id") or "").strip()
        if not rid:
            self._seq += 1
            rid = f"req-{now_ms}-{self._seq:04d}"
        ttl = int(body.get("ttl_ms") or 60_000)
        rec, created = self.ledger.submit(rid, now_ms=now_ms, expires_at_ms=now_ms + ttl)
        return {"request_id": rid, "created": created, "task": rec.to_dict()}

    def task_action(self, body: dict[str, Any], now_ms: int) -> dict[str, Any]:
        rid = str(body.get("request_id") or "").strip()
        action = str(body.get("action") or "").strip()
        if not rid or not action:
            raise ValueError("request_id / action 均必填")
        if action == "cancel":
            rec = self.ledger.cancel(rid, now_ms=now_ms)
            return {"task": rec.to_dict(), "accepted": True}
        if action == "complete":
            rec, ok = self.ledger.complete(
                rid, now_ms=now_ms, observed_at_ms=body.get("observed_at_ms")
            )
            return {"task": rec.to_dict(), "accepted": ok}
        if action == "timeout":
            rec = self.ledger.mark_timeout(rid, now_ms=now_ms)
            return {"task": rec.to_dict(), "accepted": True}
        if action == "fail":
            rec = self.ledger.fail(
                rid,
                stage=FailureStage(str(body.get("stage") or "unknown")),
                error=str(body.get("error") or "unspecified"),
            )
            return {"task": rec.to_dict(), "accepted": True}
        raise ValueError(f"未知 action: {action}")

    def task_sweep(self, now_ms: int) -> dict[str, Any]:
        return {"expired": self.ledger.sweep_expired(now_ms=now_ms)}
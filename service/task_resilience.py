"""Week 15 — 处理重复、迟到与过期任务。

官方要求（W15）：
- **事件去重、请求关联、命令有效期和取消结果优先级**；
- 明确**补传的观测仍可作为历史记录**，但**过期控制任务不能继续执行**；
- 对采集/任务链路注入**重复、乱序、超时、服务不可用**；
- 联合回归模型、实体反馈与远端状态。

当堂验证（硬性）：
- 同一事件重复到达**不重复提醒**；
- **取消/过期任务不复活**；
- 任一故障能定位到**具体环节**（超时 ≠ 失败 ≠ 取消）。
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Iterable, Optional

__all__ = [
    "TaskState",
    "FailureStage",
    "TaskRecord",
    "TaskLedger",
]


class TaskState(str, Enum):
    SUBMITTED = "submitted"
    RECEIVED = "received"
    COMPLETED = "completed"
    TIMEOUT = "timeout"
    FAILED = "failed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


# 终态一旦进入，迟到结果不得把它改回成功。
_TERMINAL = {
    TaskState.COMPLETED,
    TaskState.FAILED,
    TaskState.CANCELLED,
    TaskState.EXPIRED,
}

# 取消优先级最高：取消后不允许任何结果覆盖。
_PROTECTED = {TaskState.CANCELLED, TaskState.EXPIRED}


class FailureStage(str, Enum):
    """故障定位：必须能指出是哪一环节。"""

    ACCEPT = "accept"          # 服务器受理
    DEVICE_RECEIVE = "receive"  # 设备接收
    EXECUTE = "execute"        # 设备执行
    UPLOAD = "upload"          # 结果回传
    NETWORK = "network"        # 网络不可用
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class TaskRecord:
    request_id: str
    state: TaskState = TaskState.SUBMITTED
    created_at_ms: int = 0
    expires_at_ms: Optional[int] = None
    completed_at_ms: Optional[int] = None
    failure_stage: Optional[FailureStage] = None
    error: Optional[str] = None
    result_observed_at_ms: Optional[int] = None

    @property
    def is_terminal(self) -> bool:
        return self.state in _TERMINAL

    def is_expired(self, now_ms: int) -> bool:
        return self.expires_at_ms is not None and now_ms >= self.expires_at_ms

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "state": self.state.value,
            "created_at_ms": self.created_at_ms,
            "expires_at_ms": self.expires_at_ms,
            "completed_at_ms": self.completed_at_ms,
            "failure_stage": self.failure_stage.value if self.failure_stage else None,
            "error": self.error,
            "result_observed_at_ms": self.result_observed_at_ms,
        }


@dataclass
class TaskLedger:
    """请求账本：去重、关联、过期、取消优先级。"""

    _tasks: dict[str, TaskRecord] = field(default_factory=dict)
    _cancelled_ids: set[str] = field(default_factory=set)
    _late_results: list[dict[str, Any]] = field(default_factory=list)

    # ---- 创建 / 去重 ----

    def submit(
        self, request_id: str, *, now_ms: int, expires_at_ms: Optional[int] = None
    ) -> tuple[TaskRecord, bool]:
        """重复提交同一 request_id 视为幂等，返回 (记录, 是否新建)。"""
        if request_id in self._tasks:
            return self._tasks[request_id], False
        rec = TaskRecord(
            request_id=request_id, created_at_ms=now_ms, expires_at_ms=expires_at_ms
        )
        self._tasks[request_id] = rec
        return rec, True

    # ---- 状态推进 ----

    def mark_received(self, request_id: str) -> TaskRecord:
        return self._advance(request_id, TaskState.RECEIVED)

    def complete(
        self, request_id: str, *, now_ms: int, observed_at_ms: Optional[int] = None
    ) -> tuple[TaskRecord, bool]:
        """记录完成。若已取消/过期/已完成，则拒绝并把结果记为迟到。返回 (记录, 是否采纳)。"""
        rec = self._tasks.get(request_id)
        if rec is None:
            raise KeyError(f"未知请求: {request_id}")

        if rec.state in _PROTECTED or rec.state is TaskState.COMPLETED:
            self._late_results.append(
                {
                    "request_id": request_id,
                    "rejected_because": rec.state.value,
                    "observed_at_ms": observed_at_ms,
                    "at_ms": now_ms,
                }
            )
            return rec, False

        updated = replace(
            rec,
            state=TaskState.COMPLETED,
            completed_at_ms=now_ms,
            result_observed_at_ms=observed_at_ms,
        )
        self._tasks[request_id] = updated
        return updated, True

    def cancel(self, request_id: str, *, now_ms: int) -> TaskRecord:
        """取消优先级最高；已完成的不回退，但记录取消意图。"""
        rec = self._tasks.get(request_id)
        if rec is None:
            raise KeyError(f"未知请求: {request_id}")
        self._cancelled_ids.add(request_id)
        if rec.state is TaskState.COMPLETED:
            return rec  # 已完成任务不复活也不改写
        updated = replace(rec, state=TaskState.CANCELLED, completed_at_ms=now_ms)
        self._tasks[request_id] = updated
        return updated

    def mark_timeout(self, request_id: str, *, now_ms: int) -> TaskRecord:
        """超时只表示尚未收到结果，不等于设备故障。"""
        rec = self._tasks.get(request_id)
        if rec is None:
            raise KeyError(f"未知请求: {request_id}")
        if rec.state in _PROTECTED or rec.state is TaskState.COMPLETED:
            return rec
        updated = replace(
            rec, state=TaskState.TIMEOUT, failure_stage=FailureStage.UPLOAD
        )
        self._tasks[request_id] = updated
        return updated

    def fail(self, request_id: str, *, stage: FailureStage, error: str) -> TaskRecord:
        rec = self._tasks.get(request_id)
        if rec is None:
            raise KeyError(f"未知请求: {request_id}")
        if rec.state in _PROTECTED or rec.state is TaskState.COMPLETED:
            return rec
        updated = replace(rec, state=TaskState.FAILED, failure_stage=stage, error=error)
        self._tasks[request_id] = updated
        return updated

    # ---- 过期清扫 ----

    def sweep_expired(self, *, now_ms: int) -> list[str]:
        """把超过有效期且未完成的请求置为 EXPIRED，返回被置的 id。"""
        expired: list[str] = []
        for rid, rec in list(self._tasks.items()):
            if rec.is_terminal:
                continue
            if rec.is_expired(now_ms):
                self._tasks[rid] = replace(
                    rec,
                    state=TaskState.EXPIRED,
                    failure_stage=FailureStage.EXECUTE,
                    error="command_expired",
                )
                expired.append(rid)
        return expired

    # ---- 读取 ----

    def get(self, request_id: str) -> TaskRecord:
        try:
            return self._tasks[request_id]
        except KeyError as exc:
            raise KeyError(f"未知请求: {request_id}") from exc

    def all(self) -> tuple[TaskRecord, ...]:
        return tuple(self._tasks.values())

    def late_results(self) -> tuple[dict[str, Any], ...]:
        return tuple(self._late_results)

    def summary(self) -> dict[str, Any]:
        counts: dict[str, int] = {}
        for rec in self._tasks.values():
            counts[rec.state.value] = counts.get(rec.state.value, 0) + 1
        return {
            "total": len(self._tasks),
            "by_state": counts,
            "late_results": len(self._late_results),
            "cancelled_ids": sorted(self._cancelled_ids),
        }


def dedupe_events(events: Iterable[dict[str, Any]], *, key: str = "event_id") -> list[dict[str, Any]]:
    """按 key 去重，保留首次出现的顺序（同一事件重复到达只处理一次）。"""
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for ev in events:
        k = str(ev.get(key) or "")
        if not k:
            out.append(ev)
            continue
        if k in seen:
            continue
        seen.add(k)
        out.append(ev)
    return out


def order_by_observation_time(records: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """乱序到达时按**观测时间**重排，而不是按到达顺序。"""
    return sorted(
        records,
        key=lambda r: (
            r.get("observed_at_ms") is None,
            r.get("observed_at_ms") or 0,
        ),
    )
"""Week 14 — 断网时明确告知，恢复后正确补传。

官方要求（W14）：
- 增加 **在线 / 待发送 / 已接收 / 失败** 状态；完善本地确认、发送提示与受控重试；
- 开展**断网、恢复、队列满**测试；
- 记录消息**原始时间、补传时间**与缺失信息；
- 区分**原始观测保留策略**与**控制命令有效期**。

当堂验证（硬性）：
- 本地缓存**不得**显示为远端已收到；
- 缓存满或数据丢失**不得静默隐藏**；
- 恢复后**旧数据不得冒充实时**（补传的仍是历史观测）。

本模块不实现真实网络传输，只实现**队列状态机与语义**；传输层注入以便测试。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from typing import Any, Callable, Iterable, Optional

__all__ = [
    "DeliveryState",
    "QueuedObservation",
    "QueuedCommand",
    "OfflineQueue",
    "CommandExpired",
    "QueueFull",
]


class DeliveryState(str, Enum):
    LOCAL_SAVED = "local_saved"      # 本地已保存，远端未收
    PENDING_SEND = "pending_send"    # 待发送
    RECEIVED = "received"            # 远端已接收
    FAILED = "failed"                # 发送失败（可重试）
    DROPPED = "dropped"              # 因容量/丢失被丢弃（必须显式记录）


class CommandExpired(ValueError):
    """控制命令已过期，不得继续执行。"""


class QueueFull(RuntimeError):
    """队列已满且保留策略拒绝新数据。"""


@dataclass(frozen=True)
class QueuedObservation:
    """一条待补传的原始观测。"""

    record_id: str
    observed_at_ms: int          # 原始观测时间（补传后仍然是这个时间）
    received_at_ms: int          # 本地接收时间
    payload: dict[str, Any]
    state: DeliveryState = DeliveryState.LOCAL_SAVED
    sent_at_ms: Optional[int] = None
    attempts: int = 0
    last_error: Optional[str] = None

    @property
    def is_backfill(self) -> bool:
        """补传数据：已发送，但观测时间早于发送时间。"""
        return (
            self.sent_at_ms is not None
            and self.observed_at_ms is not None
            and self.sent_at_ms > self.observed_at_ms
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "record_id": self.record_id,
            "state": self.state.value,
            "observed_at_ms": self.observed_at_ms,
            "received_at_ms": self.received_at_ms,
            "sent_at_ms": self.sent_at_ms,
            "attempts": self.attempts,
            "last_error": self.last_error,
            "is_backfill": self.is_backfill,
            "remote_acknowledged": self.state is DeliveryState.RECEIVED,
        }


@dataclass(frozen=True)
class QueuedCommand:
    """一条控制命令：有有效期，过期即不得执行。"""

    command_id: str
    issued_at_ms: int
    expires_at_ms: int
    action: str
    params: dict[str, Any]

    def is_expired(self, now_ms: int) -> bool:
        return now_ms >= self.expires_at_ms

    def to_dict(self) -> dict[str, Any]:
        return {
            "command_id": self.command_id,
            "issued_at_ms": self.issued_at_ms,
            "expires_at_ms": self.expires_at_ms,
            "action": self.action,
            "params": dict(self.params),
        }


class OfflineQueue:
    """带容量上限与显式丢失记录的补传队列。"""

    def __init__(
        self,
        capacity: int = 100,
        *,
        transport: Optional[Callable[[QueuedObservation], bool]] = None,
    ) -> None:
        if capacity <= 0:
            raise ValueError("capacity 必须为正整数")
        self.capacity = capacity
        self._items: list[QueuedObservation] = []
        self._dropped: list[dict[str, Any]] = []
        self._transport = transport

    # ---- 入队 ----

    def enqueue(self, obs: QueuedObservation) -> QueuedObservation:
        """本地保存；容量满时**显式**丢弃最旧的未发送项并记录，不静默。"""
        if len(self._items) >= self.capacity:
            victim = next(
                (i for i in self._items if i.state is DeliveryState.LOCAL_SAVED), None
            )
            if victim is None:
                victim = self._items[0]
            self._items.remove(victim)
            self._dropped.append(
                {
                    "record_id": victim.record_id,
                    "reason": "queue_full",
                    "observed_at_ms": victim.observed_at_ms,
                    "dropped_at_ms": obs.received_at_ms,
                }
            )
        saved = replace(obs, state=DeliveryState.LOCAL_SAVED)
        self._items.append(saved)
        return saved

    # ---- 发送 ----

    def flush(self, *, now_ms: int, online: bool) -> dict[str, Any]:
        """尝试把本地保存项发出去。离线时只标记 pending_send，绝不标记已接收。"""
        sent = 0
        failed = 0
        pending = 0

        for idx, item in enumerate(list(self._items)):
            if item.state is DeliveryState.RECEIVED:
                continue
            if not online:
                self._items[idx] = replace(item, state=DeliveryState.PENDING_SEND)
                pending += 1
                continue

            ok = False
            err: Optional[str] = None
            if self._transport is not None:
                try:
                    ok = bool(self._transport(item))
                    if not ok:
                        err = "transport_rejected"
                except Exception as exc:  # noqa: BLE001 - 传输失败不得中断其余项
                    ok = False
                    err = f"{exc.__class__.__name__}"
            else:
                ok = True  # 无传输层时视为本地直发成功（仅用于测试）

            if ok:
                self._items[idx] = replace(
                    item,
                    state=DeliveryState.RECEIVED,
                    sent_at_ms=now_ms,
                    attempts=item.attempts + 1,
                    last_error=None,
                )
                sent += 1
            else:
                self._items[idx] = replace(
                    item,
                    state=DeliveryState.FAILED,
                    attempts=item.attempts + 1,
                    last_error=err or "unknown",
                )
                failed += 1

        return {
            "online": online,
            "sent": sent,
            "failed": failed,
            "pending": pending,
            "dropped_total": len(self._dropped),
        }

    # ---- 读取 ----

    def items(self) -> tuple[QueuedObservation, ...]:
        return tuple(self._items)

    def dropped(self) -> tuple[dict[str, Any], ...]:
        return tuple(self._dropped)

    def counts(self) -> dict[str, int]:
        out = {s.value: 0 for s in DeliveryState}
        for i in self._items:
            out[i.state.value] += 1
        out["dropped_recorded"] = len(self._dropped)
        return out

    def user_status(self, *, online: bool) -> dict[str, Any]:
        """面向用户的状态：本地已保存 ≠ 远端已收到。"""
        c = self.counts()
        return {
            "online": online,
            "local_saved": c[DeliveryState.LOCAL_SAVED.value],
            "pending_send": c[DeliveryState.PENDING_SEND.value],
            "received": c[DeliveryState.RECEIVED.value],
            "failed": c[DeliveryState.FAILED.value],
            "dropped": len(self._dropped),
            "message": (
                f"本地已保存 {c[DeliveryState.LOCAL_SAVED.value] + c[DeliveryState.PENDING_SEND.value]} 条，"
                f"远端已接收 {c[DeliveryState.RECEIVED.value]} 条"
                + (f"，已丢弃 {len(self._dropped)} 条（容量不足）" if self._dropped else "")
            ),
            "caveat": "本地保存不代表远端已收到；补传数据仍按原观测时间记为历史。",
        }


def execute_command(cmd: QueuedCommand, *, now_ms: int) -> dict[str, Any]:
    """执行控制命令前必须校验有效期。"""
    if cmd.is_expired(now_ms):
        raise CommandExpired(
            f"命令 {cmd.command_id} 已于 {cmd.expires_at_ms} 过期，不执行（过期不等于设备故障）"
        )
    return {"command_id": cmd.command_id, "action": cmd.action, "executed": True}
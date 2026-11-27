"""Week 12 — 让用户纠错影响后续提醒。

官方要求（W12）：
- 主动提醒的**触发、去重、冷却与显式偏好**；
- 有限反馈规则：**确认 / 纠正 / 忽略 / 稍后 / 恢复默认**；
- 用户反馈记录、短期上下文更新、**配置版本回退**；
- 比较修改前后的**重复提醒次数**与任务结果；
- 能查看并清除本轮偏好。

硬性约束：
- 这是**显式规则 + 显式偏好**，**不是**在线学习或自动个性化。不得把保存反馈说成模型已学会。
- 偏好必须可查看、可回退、可恢复默认。
- 同一事件重放**不得**重复触发提醒；用户关闭后不得继续打扰。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Iterable, Optional

__all__ = [
    "FeedbackAction",
    "ReminderDecision",
    "Preference",
    "PreferenceStore",
    "ReminderGate",
    "DEFAULT_IGNORE_COOLDOWN_MS",
    "DEFAULT_SNOOZE_MS",
    "DEFAULT_MAX_REMINDERS",
    "NOT_LEARNING_NOTE",
]

DEFAULT_IGNORE_COOLDOWN_MS = 600_000       # 忽略后 10 分钟
DEFAULT_SNOOZE_MS = 300_000                # 稍后 5 分钟
DEFAULT_MAX_REMINDERS = 3                  # 同一事件最多提醒次数

NOT_LEARNING_NOTE = (
    "本模块只维护显式规则与用户显式偏好，不做在线学习、不做自动个性化；"
    "保存反馈不等于模型能力提升。"
)


class FeedbackAction(str, Enum):
    CONFIRM = "confirm"                 # 确认，继续正常提醒策略
    CORRECT = "correct"                 # 纠正判断，降低同类提醒
    IGNORE = "ignore"                   # 忽略，进入冷却
    SNOOZE = "snooze"                    # 稍后
    RESTORE_DEFAULT = "restore_default"  # 恢复默认偏好


@dataclass(frozen=True)
class Preference:
    """某类提醒（source+reason）的显式偏好。"""

    source: str
    reason: str
    muted: bool = False
    snooze_until_ms: Optional[int] = None
    ignore_cooldown_until_ms: Optional[int] = None
    max_reminders: int = DEFAULT_MAX_REMINDERS

    @property
    def key(self) -> str:
        return f"{self.source}|{self.reason}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "reason": self.reason,
            "muted": self.muted,
            "snooze_until_ms": self.snooze_until_ms,
            "ignore_cooldown_until_ms": self.ignore_cooldown_until_ms,
            "max_reminders": self.max_reminders,
        }


@dataclass(frozen=True)
class PreferenceSnapshot:
    """一个可回退的偏好版本。"""

    version: int
    created_at_ms: int
    action: str
    target: str
    prefs: dict[str, Preference]
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "created_at_ms": self.created_at_ms,
            "action": self.action,
            "target": self.target,
            "pref_count": len(self.prefs),
            "note": self.note,
        }


@dataclass(frozen=True)
class ReminderDecision:
    """是否提醒，以及为什么。"""

    remind: bool
    reason: str
    event_key: str
    suppressed_by: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "remind": self.remind,
            "reason": self.reason,
            "event_key": self.event_key,
            "suppressed_by": self.suppressed_by,
        }


class PreferenceStore:
    """版本化偏好存储：每次变更产生一个新版本，可回退、可恢复默认。"""

    def __init__(self, max_history: int = 50) -> None:
        self._prefs: dict[str, Preference] = {}
        self._history: list[PreferenceSnapshot] = []
        self._version = 0
        self._max_history = max_history
        self._reminder_counts: dict[str, int] = {}
        self._emitted = 0
        self._suppressed = 0
        self._record(BaseAction.SYSTEM_INIT.value, "init")

    # ---- 读取 ----

    @property
    def version(self) -> int:
        return self._version

    @property
    def history(self) -> tuple[PreferenceSnapshot, ...]:
        return tuple(self._history)

    def get(self, source: str, reason: str) -> Preference:
        return self._prefs.get(
            f"{source}|{reason}", Preference(source=source, reason=reason)
        )

    def all(self) -> dict[str, dict[str, Any]]:
        return {k: p.to_dict() for k, p in self._prefs.items()}

    def stats(self) -> dict[str, Any]:
        return {
            "version": self._version,
            "emitted": self._emitted,
            "suppressed": self._suppressed,
            "reminder_counts": dict(self._reminder_counts),
            "channels": len(self._prefs),
        }

    # ---- 写入 ----

    def apply(
        self,
        action: FeedbackAction | str,
        *,
        source: str,
        reason: str,
        now_ms: int,
        ignore_cooldown_ms: int = DEFAULT_IGNORE_COOLDOWN_MS,
        snooze_ms: int = DEFAULT_SNOOZE_MS,
    ) -> PreferenceSnapshot:
        act = FeedbackAction(action) if not isinstance(action, FeedbackAction) else action
        key = f"{source}|{reason}"
        cur = self.get(source, reason)

        if act is FeedbackAction.CONFIRM:
            new = replace(cur, muted=False, snooze_until_ms=None, ignore_cooldown_until_ms=None)
        elif act is FeedbackAction.CORRECT:
            # 纠正：同类提醒降级为最多 1 次，并立即进入冷却
            new = replace(
                cur,
                max_reminders=1,
                muted=False,
                snooze_until_ms=None,
                ignore_cooldown_until_ms=now_ms + ignore_cooldown_ms,
            )
        elif act is FeedbackAction.IGNORE:
            new = replace(cur, ignore_cooldown_until_ms=now_ms + ignore_cooldown_ms)
        elif act is FeedbackAction.SNOOZE:
            new = replace(cur, snooze_until_ms=now_ms + snooze_ms)
        elif act is FeedbackAction.RESTORE_DEFAULT:
            self._prefs.pop(key, None)
            self._reminder_counts.pop(key, None)
            return self._record(act.value, key, note="恢复该类默认；计数一并清除")
        else:  # pragma: no cover - Enum 已穷尽
            raise ValueError(f"未知动作: {action}")

        self._prefs[key] = new
        return self._record(act.value, key)

    def rollback(self, version: int) -> PreferenceSnapshot:
        """回退到指定历史版本（配置版本回退）。"""
        target = next((s for s in self._history if s.version == version), None)
        if target is None:
            raise KeyError(f"不存在版本 {version}")
        self._prefs = dict(target.prefs)
        self._version = target.version
        self._history = [s for s in self._history if s.version <= version]
        return target

    def clear_round(self) -> None:
        """清除本轮偏好（不删除历史版本）。"""
        self._prefs.clear()
        self._reminder_counts.clear()

    # ---- 内部 ----

    def _record(self, action: str, target: str, note: str = "") -> PreferenceSnapshot:
        self._version += 1
        snap = PreferenceSnapshot(
            version=self._version,
            created_at_ms=int(time.time() * 1000),
            action=action,
            target=target,
            prefs=dict(self._prefs),
            note=note,
        )
        self._history.append(snap)
        if len(self._history) > self._max_history:
            self._history = self._history[-self._max_history :]
        return snap

    # 供 ReminderGate 记账
    def _bump_emitted(self, key: str) -> None:
        self._emitted += 1
        self._reminder_counts[key] = self._reminder_counts.get(key, 0) + 1

    def _bump_suppressed(self) -> None:
        self._suppressed += 1


class BaseAction(str, Enum):
    """内部动作，仅用于初始化版本记录。"""

    SYSTEM_INIT = "system_init"


class ReminderGate:
    """决定是否发出提醒：去重 → 冷却 → 稍后 → 静音 → 次数上限。"""

    def __init__(self, store: PreferenceStore) -> None:
        self.store = store
        self._seen_event_ids: set[str] = set()

    def evaluate(
        self,
        *,
        event_id: str,
        source: str,
        reason: str,
        now_ms: int,
    ) -> ReminderDecision:
        key = f"{source}|{reason}"

        # 1) 同一事件重放不得重复提醒
        if event_id in self._seen_event_ids:
            self.store._bump_suppressed()
            return ReminderDecision(False, "duplicate_event", event_id, "dedup")

        self._seen_event_ids.add(event_id)
        pref = self.store.get(source, reason)

        # 2) 静音
        if pref.muted:
            self.store._bump_suppressed()
            return ReminderDecision(False, "muted", event_id, "muted")

        # 3) 稍后
        if pref.snooze_until_ms is not None and now_ms < pref.snooze_until_ms:
            self.store._bump_suppressed()
            return ReminderDecision(False, "snoozed", event_id, "snooze")

        # 4) 忽略后的冷却
        if (
            pref.ignore_cooldown_until_ms is not None
            and now_ms < pref.ignore_cooldown_until_ms
        ):
            self.store._bump_suppressed()
            return ReminderDecision(False, "cooldown", event_id, "cooldown")

        # 5) 次数上限
        if self.store._reminder_counts.get(key, 0) >= pref.max_reminders:
            self.store._bump_suppressed()
            return ReminderDecision(False, "max_reminders", event_id, "max_reminders")

        self.store._bump_emitted(key)
        return ReminderDecision(True, "allowed", event_id)

    def reset_seen(self) -> None:
        """清空去重集合（仅用于测试或新会话）。"""
        self._seen_event_ids.clear()
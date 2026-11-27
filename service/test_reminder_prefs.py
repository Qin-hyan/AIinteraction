"""Week 12 用户纠错与提醒偏好 — 单元测试。"""

from __future__ import annotations

import pytest

from .reminder_prefs import (
    DEFAULT_IGNORE_COOLDOWN_MS,
    DEFAULT_MAX_REMINDERS,
    NOT_LEARNING_NOTE,
    FeedbackAction,
    PreferenceStore,
    ReminderGate,
)


def store() -> PreferenceStore:
    return PreferenceStore()


def gate(s: PreferenceStore | None = None):
    s = s or store()
    return s, ReminderGate(s)


# ------------------------------------------------------------ 去重与冷却


def test_duplicate_event_not_reminded_twice():
    s, g = gate()
    first = g.evaluate(event_id="e1", source="vision", reason="too_dark", now_ms=0)
    second = g.evaluate(event_id="e1", source="vision", reason="too_dark", now_ms=1)
    assert first.remind is True
    assert second.remind is False
    assert second.suppressed_by == "dedup"


def test_ignore_starts_cooldown():
    s, g = gate()
    s.apply(FeedbackAction.IGNORE, source="vision", reason="too_dark", now_ms=1_000)
    d = g.evaluate(event_id="e2", source="vision", reason="too_dark", now_ms=2_000)
    assert d.remind is False and d.suppressed_by == "cooldown"


def test_cooldown_expires():
    s, g = gate()
    s.apply(FeedbackAction.IGNORE, source="vision", reason="too_dark", now_ms=0)
    later = DEFAULT_IGNORE_COOLDOWN_MS + 1
    d = g.evaluate(event_id="e3", source="vision", reason="too_dark", now_ms=later)
    assert d.remind is True


def test_cooldown_is_scoped_to_source_and_reason():
    s, g = gate()
    s.apply(FeedbackAction.IGNORE, source="vision", reason="too_dark", now_ms=0)
    d = g.evaluate(event_id="e4", source="vision", reason="low_detail", now_ms=1_000)
    assert d.remind is True


def test_snooze_blocks_then_allows():
    s, g = gate()
    s.apply(FeedbackAction.SNOOZE, source="vision", reason="too_dark", now_ms=0)
    blocked = g.evaluate(event_id="e5", source="vision", reason="too_dark", now_ms=1_000)
    assert blocked.remind is False and blocked.suppressed_by == "snooze"
    allowed = g.evaluate(
        event_id="e6", source="vision", reason="too_dark", now_ms=10_000_000
    )
    assert allowed.remind is True


# ------------------------------------------------------------ 各动作语义


def test_confirm_clears_cooldown_and_snooze():
    s = store()
    s.apply(FeedbackAction.IGNORE, source="vision", reason="x", now_ms=0)
    s.apply(FeedbackAction.SNOOZE, source="vision", reason="x", now_ms=0)
    s.apply(FeedbackAction.CONFIRM, source="vision", reason="x", now_ms=1)
    p = s.get("vision", "x")
    assert p.ignore_cooldown_until_ms is None and p.snooze_until_ms is None
    assert p.muted is False


def test_correct_downgrades_and_cools_down():
    s = store()
    s.apply(FeedbackAction.CORRECT, source="vision", reason="x", now_ms=0)
    p = s.get("vision", "x")
    assert p.max_reminders == 1
    assert p.ignore_cooldown_until_ms is not None


def test_restore_default_removes_preference():
    s = store()
    s.apply(FeedbackAction.IGNORE, source="vision", reason="x", now_ms=0)
    assert s.get("vision", "x").ignore_cooldown_until_ms is not None
    s.apply(FeedbackAction.RESTORE_DEFAULT, source="vision", reason="x", now_ms=1)
    p = s.get("vision", "x")
    assert p.ignore_cooldown_until_ms is None
    assert p.max_reminders == DEFAULT_MAX_REMINDERS


def test_unknown_action_rejected():
    s = store()
    with pytest.raises(ValueError):
        s.apply("learn", source="vision", reason="x", now_ms=0)


# ------------------------------------------------------------ 次数上限


def test_max_reminders_caps_repeats():
    s, g = gate()
    emitted = 0
    for i in range(10):
        d = g.evaluate(event_id=f"e{i}", source="vision", reason="too_dark", now_ms=0)
        emitted += 1 if d.remind else 0
    assert emitted == DEFAULT_MAX_REMINDERS
    assert g.evaluate(event_id="last", source="vision", reason="too_dark", now_ms=0).suppressed_by == "max_reminders"


# ------------------------------------------------------------ 版本与回退


def test_versions_increase_and_are_listed():
    s = store()
    v0 = s.version
    s.apply(FeedbackAction.IGNORE, source="a", reason="b", now_ms=0)
    assert s.version == v0 + 1
    assert len(s.history) >= 2


def test_rollback_restores_previous_state():
    s = store()
    keep = s.version
    s.apply(FeedbackAction.IGNORE, source="a", reason="b", now_ms=0)
    assert s.get("a", "b").ignore_cooldown_until_ms is not None
    s.rollback(keep)
    assert s.get("a", "b").ignore_cooldown_until_ms is None
    assert s.version == keep


def test_rollback_unknown_version_raises():
    with pytest.raises(KeyError):
        store().rollback(9999)


def test_clear_round_removes_prefs_and_counts():
    s = store()
    s.apply(FeedbackAction.IGNORE, source="a", reason="b", now_ms=0)
    s.clear_round()
    assert s.all() == {}
    assert s.stats()["reminder_counts"] == {}


def test_restore_default_clears_reminder_count():
    s, g = gate()
    g.evaluate(event_id="e1", source="v", reason="r", now_ms=0)
    assert s.stats()["reminder_counts"]["v|r"] == 1
    s.apply(FeedbackAction.RESTORE_DEFAULT, source="v", reason="r", now_ms=1)
    assert "v|r" not in s.stats()["reminder_counts"]


# ------------------------------------------------------------ 前后对照


def test_ignore_reduces_repeat_count_vs_baseline():
    """前后对照：忽略后同类重复提醒显著减少。"""
    # 基线：不施加任何偏好
    base_store, base_gate = gate()
    base_hits = sum(
        1
        for i in range(5)
        if base_gate.evaluate(
            event_id=f"b{i}", source="vision", reason="too_dark", now_ms=0
        ).remind
    )

    # 施加「忽略」后
    s, g = gate()
    s.apply(FeedbackAction.IGNORE, source="vision", reason="too_dark", now_ms=0)
    after_hits = sum(
        1
        for i in range(5)
        if g.evaluate(
            event_id=f"a{i}", source="vision", reason="too_dark", now_ms=1_000
        ).remind
    )

    assert base_hits > after_hits
    assert after_hits == 0


# ------------------------------------------------------------ 非学习声明


def test_module_declares_not_learning():
    assert "不做在线学习" in NOT_LEARNING_NOTE
    assert "不等于模型能力提升" in NOT_LEARNING_NOTE


def test_stats_shape():
    s = store()
    st = s.stats()
    assert set(st) == {"version", "emitted", "suppressed", "reminder_counts", "channels"}


def test_preference_key_shape():
    from .reminder_prefs import Preference

    assert Preference(source="vision", reason="too_dark").key == "vision|too_dark"
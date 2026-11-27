"""跨周集成与异常测试：W10 观测 → W11 上下文 → W12 提醒偏好 → W14 离线补传 → W15 任务账本。

目的：验证**跨模块不变量**，而非单模块行为。单模块测试各自通过，
但组合后仍可能违反课程硬性约束（如回放位置被当成当前位置、补传被当成实时）。

真实执行；不依赖网络与设备。
"""

from __future__ import annotations

from .context_assembly import ContextAssembler, RULE_VERSION
from .observations import (
    SOURCE_ACCEL,
    SOURCE_LOCATION,
    SOURCE_NETWORK,
    Observation,
    ObservationRegistry,
    SourceKind,
)
from .offline_queue import (
    CommandExpired,
    OfflineQueue,
    QueuedCommand,
    QueuedObservation,
    execute_command,
)
from .reminder_prefs import FeedbackAction, PreferenceStore, ReminderGate
from .task_resilience import FailureStage, TaskLedger, TaskState


# ---------------------------------------------------------------- 场景 1
# 完整链路：采集 → 组装上下文 → 触发提醒 → 用户忽略 → 不再打扰


def test_scenario_observe_then_remind_then_ignore():
    reg = ObservationRegistry(stale_after_ms=10_000)
    now = 9_000

    # 惯性数据到达（真实 live）
    reg.ingest(
        Observation(
            source=SOURCE_ACCEL,
            source_kind=SourceKind.LIVE,
            observed_at_ms=8_500,
            payload={"accel_x": 1, "accel_y": 2, "accel_z": 1000},
        )
    )
    ctx = ContextAssembler(reg).assemble(now)
    assert ctx.rule_version == RULE_VERSION
    assert any(f.key == "inertial_reading" for f in ctx.facts)
    # 惯性存在不得产生位置事实
    assert not any(f.key == "current_position" for f in ctx.facts)
    assert not any("位置可用" in f.statement for f in ctx.facts)

    store = PreferenceStore()
    gate = ReminderGate(store)

    first = gate.evaluate(event_id="e1", source="accel", reason="stale_soon", now_ms=now)
    assert first.remind is True

    # 用户忽略
    store.apply(FeedbackAction.IGNORE, source="accel", reason="stale_soon", now_ms=now)

    # 冷却期内同类不再打扰，但不同原因仍可提醒
    assert gate.evaluate(event_id="e2", source="accel", reason="stale_soon", now_ms=now + 1000).remind is False
    assert gate.evaluate(event_id="e3", source="accel", reason="other", now_ms=now + 1000).remind is True


# ---------------------------------------------------------------- 场景 2
# 回放位置贯穿全链路都不得变成"当前位置"


def test_scenario_replay_location_never_becomes_current_anywhere():
    reg = ObservationRegistry(stale_after_ms=10_000)
    reg.ingest(
        Observation(
            source=SOURCE_LOCATION,
            source_kind=SourceKind.REPLAY,
            observed_at_ms=1_000,
            payload={"lat": 31.2, "lon": 121.5},
        )
    )
    reg.ingest(
        Observation(
            source=SOURCE_NETWORK,
            source_kind=SourceKind.LIVE,
            observed_at_ms=8_000,
            payload={"reachable": True},
        )
    )
    now = 9_000

    # 观测层
    assert reg.describe_current_state(now)["position_available"] is False
    # 派生状态层
    assert reg.snapshot(now)[SOURCE_LOCATION].source_kind is SourceKind.REPLAY
    # 决策层
    ctx = ContextAssembler(reg).assemble(now)
    assert not any(f.key == "current_position" for f in ctx.facts)
    assert any(f.key == "historical_position_sample" for f in ctx.facts)
    # 冲突必须如实报告：网络可达但位置未更新
    assert any(c.key == "network_online_location_not_updated" for c in ctx.conflicts)
    # 待确认项明确要求用户选择，而不是替用户决定
    assert any(p.key == "position_not_current" for p in ctx.pending)


# ---------------------------------------------------------------- 场景 3
# 离线补传：观测时间不变、不冒充实时、队列满显式记录


def test_scenario_offline_backfill_keeps_history_semantics():
    q = OfflineQueue(capacity=2, transport=lambda item: True)

    q.enqueue(QueuedObservation("r1", observed_at_ms=1_000, received_at_ms=1_100, payload={}))
    q.enqueue(QueuedObservation("r2", observed_at_ms=2_000, received_at_ms=2_100, payload={}))

    # 断网：只标 pending，绝不标 received
    r = q.flush(now_ms=5_000, online=False)
    assert r["sent"] == 0 and r["pending"] == 2
    for item in q.items():
        assert item.sent_at_ms is None
        assert item.state.value == "pending_send"

    # 超出容量：显式丢弃最旧并留痕
    q.enqueue(QueuedObservation("r3", observed_at_ms=3_000, received_at_ms=3_100, payload={}))
    assert len(q.dropped()) == 1
    assert q.dropped()[0]["record_id"] == "r1"
    assert q.user_status(online=False)["dropped"] == 1

    # 恢复：发送成功，观测时间保持不变，标记为补传
    q.flush(now_ms=9_000, online=True)
    sent = [i for i in q.items() if i.state.value == "received"]
    assert sent, "恢复后应有已接收项"
    for item in sent:
        assert item.observed_at_ms < item.sent_at_ms
        assert item.is_backfill is True
        assert item.to_dict()["is_backfill"] is True


# ---------------------------------------------------------------- 场景 4
# 任务链路：取消优先级 + 过期 + 超时三者交叉


def test_scenario_cancel_expiry_timeout_interaction():
    ledger = TaskLedger()

    ledger.submit("r-cancel", now_ms=0, expires_at_ms=10_000)
    ledger.submit("r-expire", now_ms=0, expires_at_ms=1_000)
    ledger.submit("r-timeout", now_ms=0, expires_at_ms=10_000)

    ledger.cancel("r-cancel", now_ms=500)
    expired = ledger.sweep_expired(now_ms=2_000)
    ledger.mark_timeout("r-timeout", now_ms=2_000)

    assert expired == ["r-expire"]
    assert ledger.get("r-expire").state is TaskState.EXPIRED
    assert ledger.get("r-expire").error == "command_expired"
    assert ledger.get("r-timeout").state is TaskState.TIMEOUT
    assert ledger.get("r-timeout").failure_stage is FailureStage.UPLOAD

    # 迟到结果不得复活取消/过期任务
    for rid in ("r-cancel", "r-expire"):
        rec, accepted = ledger.complete(rid, now_ms=3_000, observed_at_ms=2_500)
        assert accepted is False
        assert rec.state in {TaskState.CANCELLED, TaskState.EXPIRED}

    # 迟到结果仍可被记录（作为历史证据），但不算完成
    assert len(ledger.late_results()) == 2

    # 已超时任务允许被后续迟到结果更正为完成（超时≠失败）
    rec, accepted = ledger.complete("r-timeout", now_ms=3_000, observed_at_ms=2_800)
    assert accepted is True and rec.state is TaskState.COMPLETED


# ---------------------------------------------------------------- 场景 5
# 过期控制命令不得执行；补传观测仍可作为历史记录


def test_scenario_expired_command_rejected_but_history_kept():
    cmd = QueuedCommand(
        command_id="c1", issued_at_ms=0, expires_at_ms=1_000, action="capture", params={}
    )
    try:
        execute_command(cmd, now_ms=5_000)
        raise AssertionError("过期命令不应执行")
    except CommandExpired as exc:
        assert "不等于设备故障" in str(exc)

    reg = ObservationRegistry(stale_after_ms=1_000)
    reg.ingest(
        Observation(
            source=SOURCE_ACCEL,
            source_kind=SourceKind.LIVE,
            observed_at_ms=1_000,
            received_at_ms=90_000,   # 很晚才补传到手
            payload={"accel_x": 1, "accel_y": 2, "accel_z": 3},
        )
    )
    state = reg.state_of(SOURCE_ACCEL, now_ms=95_000)
    # 补传数据按原观测时间判为陈旧，而不是"刚收到所以新鲜"
    assert state.status.value == "stale"
    assert state.observed_at_ms == 1_000
    assert state.received_at_ms == 90_000
    # 但历史仍然保留
    assert len(reg.history) == 1


# ---------------------------------------------------------------- 场景 6
# 失败不掩盖历史有效观测（跨层）


def test_scenario_failure_does_not_hide_previous_valid_observation():
    reg = ObservationRegistry(stale_after_ms=10_000)
    reg.ingest(
        Observation(
            source=SOURCE_ACCEL,
            source_kind=SourceKind.LIVE,
            observed_at_ms=1_000,
            payload={"accel_x": 5, "accel_y": 6, "accel_z": 7},
        )
    )
    reg.record_failure(SOURCE_ACCEL, "i2c_read_error")
    now = 2_000

    state = reg.state_of(SOURCE_ACCEL, now)
    assert state.status.value == "failed"
    assert state.last_error == "i2c_read_error"

    ctx = ContextAssembler(reg).assemble(now)
    # 决策层必须追问，而不是宣称有可用惯性读数
    assert any(p.key == "accel_failed" for p in ctx.pending)
    assert not any(f.key == "inertial_reading" for f in ctx.facts)
    # 历史观测仍然可读
    assert reg.latest(SOURCE_ACCEL) is not None
    assert len(reg.history) == 2

# ---------------------------------------------------------------- 场景 7
# 离线降级联动：网络失败 → 能力表阻断云端 → 队列全部 pending


def test_scenario_offline_degrades_capability_and_queue_together():
    from .capability_router import (
        Capability,
        CapabilityRouter,
        RuntimeLocation,
    )

    reg = ObservationRegistry(stale_after_ms=10_000)
    reg.record_failure(SOURCE_NETWORK, "device_unreachable")
    now = 2_000
    online = reg.state_of(SOURCE_NETWORK, now).status.value == "success"
    assert online is False

    router = CapabilityRouter(
        [
            Capability(name="local_feedback", location=RuntimeLocation.DEVICE, verified_on_device=True),
            Capability(name="dbcnn", location=RuntimeLocation.NEAR_EDGE_PC),
            Capability(name="llm_nlu", location=RuntimeLocation.CLOUD, requires_network=True),
        ]
    )
    av = router.available(online=online)
    usable = {u["name"] for u in av["usable"]}
    blocked = {b["name"]: b for b in av["blocked"]}
    # 云端必须被阻断且给出可读原因；本地能力仍可用
    assert "llm_nlu" in blocked
    assert blocked["llm_nlu"]["blocked_reason"] == "network_offline"
    assert {"local_feedback", "dbcnn"} <= usable

    q = OfflineQueue(transport=lambda item: True)
    q.enqueue(QueuedObservation("r1", observed_at_ms=1_000, received_at_ms=1_100, payload={}))
    res = q.flush(now_ms=now, online=False)
    assert res["sent"] == 0
    assert q.user_status(online=False)["received"] == 0
    # 离线时绝不能出现"远端已接收"
    assert all(i.state.value != "received" for i in q.items())


# ---------------------------------------------------------------- 场景 8
# 偏好回退联动：忽略 → 回退 → 提醒恢复


def test_scenario_preference_rollback_restores_reminding():
    store = PreferenceStore()
    gate = ReminderGate(store)
    base_version = store.version

    store.apply(FeedbackAction.IGNORE, source="vision", reason="too_dark", now_ms=0)
    assert gate.evaluate(event_id="e1", source="vision", reason="too_dark", now_ms=100).remind is False

    # 配置版本回退后，冷却消失，提醒恢复
    store.rollback(base_version)
    assert store.get("vision", "too_dark").ignore_cooldown_until_ms is None
    assert gate.evaluate(event_id="e2", source="vision", reason="too_dark", now_ms=100).remind is True


# ---------------------------------------------------------------- 场景 9
# 超时后迟到结果 + 用户已忽略提醒：任务可完成，但不得重复打扰


def test_scenario_late_result_completes_but_does_not_renotify():
    ledger = TaskLedger()
    ledger.submit("r1", now_ms=0, expires_at_ms=100_000)
    ledger.mark_timeout("r1", now_ms=5_000)
    assert ledger.get("r1").state is TaskState.TIMEOUT

    store = PreferenceStore()
    gate = ReminderGate(store)
    # 超时触发过一次提醒，用户忽略
    assert gate.evaluate(event_id="t1", source="task", reason="timeout", now_ms=5_000).remind is True
    store.apply(FeedbackAction.IGNORE, source="task", reason="timeout", now_ms=5_100)

    # 迟到结果到达：任务可被更正为完成（超时≠失败）
    rec, accepted = ledger.complete("r1", now_ms=8_000, observed_at_ms=4_900)
    assert accepted is True and rec.state is TaskState.COMPLETED

    # 但同类提醒仍在冷却，不得因迟到结果再次打扰
    assert gate.evaluate(event_id="t2", source="task", reason="timeout", now_ms=8_100).remind is False
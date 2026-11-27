"""Week 10 多源观测与当前状态 — 单元测试。

对应官方任务卡 W10 的当堂验证点：
- 补传数据按原观测时间解释（接收晚 ≠ 数据新）
- GNSS 无有效解不直接写成设备故障
- 无证据时不补造位置
- 未尝试 / 失败 / 成功 / 陈旧 四态区分
- 各来源独立状态与数据年龄
"""

from __future__ import annotations

import pytest

from .observations import (
    DEFAULT_STALE_AFTER_MS,
    SOURCE_ACCEL,
    SOURCE_LOCATION,
    SOURCE_NETWORK,
    AcquisitionStatus,
    DataSourceError,
    Observation,
    ObservationRegistry,
    SourceKind,
    TimeQuality,
)


def accel_obs(**kwargs) -> Observation:
    payload = kwargs.pop("payload", {"accel_x": 10, "accel_y": -20, "accel_z": 1000})
    return Observation(
        source=SOURCE_ACCEL,
        source_kind=kwargs.pop("source_kind", SourceKind.LIVE),
        payload=payload,
        **kwargs,
    )


# ---------------------------------------------------------------- 来源血统


def test_accel_cannot_carry_position_fields():
    """加速度计绝不能被写成绝对位置。"""
    with pytest.raises(DataSourceError, match="不允许携带位置字段"):
        accel_obs(payload={"accel_x": 1, "lat": 31.2, "lon": 121.5})


def test_accel_cannot_fake_position_via_aliases():
    for key in ("latitude", "lng", "altitude", "position", "fix"):
        with pytest.raises(DataSourceError):
            accel_obs(payload={key: 1})


def test_live_location_requires_real_position():
    with pytest.raises(DataSourceError, match="必须携带真实位置字段"):
        Observation(
            source=SOURCE_LOCATION,
            source_kind=SourceKind.LIVE,
            observed_at_ms=1000,
            payload={"status": "ok"},
        )


def test_replay_location_may_carry_position_and_stays_labelled():
    obs = Observation(
        source=SOURCE_LOCATION,
        source_kind=SourceKind.REPLAY,
        observed_at_ms=1000,
        payload={"lat": 31.2, "lon": 121.5},
    )
    assert obs.source_kind is SourceKind.REPLAY


def test_live_location_with_position_is_allowed():
    obs = Observation(
        source=SOURCE_LOCATION,
        source_kind=SourceKind.LIVE,
        observed_at_ms=1000,
        payload={"lat": 31.2, "lon": 121.5},
    )
    assert obs.ok


def test_invalid_enum_types_rejected():
    with pytest.raises(DataSourceError, match="source_kind"):
        Observation(source=SOURCE_ACCEL, source_kind="live")
    with pytest.raises(DataSourceError, match="time_quality"):
        Observation(source=SOURCE_ACCEL, source_kind=SourceKind.LIVE, time_quality="wall")


def test_negative_timestamps_rejected():
    with pytest.raises(DataSourceError, match="observed_at_ms"):
        accel_obs(observed_at_ms=-1)


# ---------------------------------------------------------------- 四态与新鲜度


def test_untried_source_is_not_attempted_not_failed():
    reg = ObservationRegistry()
    state = reg.state_of(SOURCE_ACCEL, now_ms=10_000)
    assert state.status is AcquisitionStatus.NOT_ATTEMPTED
    assert state.last_error is None


def test_fresh_observation_is_success_with_age():
    reg = ObservationRegistry()
    reg.ingest(accel_obs(observed_at_ms=1_000, received_at_ms=1_100))
    state = reg.state_of(SOURCE_ACCEL, now_ms=5_000)
    assert state.status is AcquisitionStatus.SUCCESS
    assert state.data_age_ms == 4_000
    assert state.fresh is True


def test_old_observation_becomes_stale():
    reg = ObservationRegistry(stale_after_ms=60_000)
    reg.ingest(accel_obs(observed_at_ms=1_000))
    state = reg.state_of(SOURCE_ACCEL, now_ms=100_000)
    assert state.status is AcquisitionStatus.STALE
    assert state.data_age_ms == 99_000
    assert state.fresh is False


def test_late_delivery_keeps_original_observation_time():
    """核心：补传数据按原观测时间解释，接收晚不代表数据新。"""
    reg = ObservationRegistry(stale_after_ms=60_000)
    reg.ingest(accel_obs(observed_at_ms=1_000, received_at_ms=90_000))
    state = reg.state_of(SOURCE_ACCEL, now_ms=95_000)
    assert state.status is AcquisitionStatus.STALE
    assert state.observed_at_ms == 1_000
    assert state.received_at_ms == 90_000
    assert state.data_age_ms == 94_000


def test_older_observation_does_not_overwrite_newer():
    reg = ObservationRegistry()
    reg.ingest(accel_obs(observed_at_ms=9_000, payload={"accel_x": 1}))
    reg.ingest(accel_obs(observed_at_ms=2_000, payload={"accel_x": 2}))
    assert reg.latest(SOURCE_ACCEL).payload["accel_x"] == 1


def test_failed_observation_is_failed_state():
    reg = ObservationRegistry()
    reg.record_failure(SOURCE_ACCEL, "i2c_read_error", observed_at_ms=1_000)
    state = reg.state_of(SOURCE_ACCEL, now_ms=2_000)
    assert state.status is AcquisitionStatus.FAILED
    assert state.last_error == "i2c_read_error"


def test_failure_after_success_marks_failed_but_keeps_old_observation():
    reg = ObservationRegistry()
    reg.ingest(accel_obs(observed_at_ms=1_000))
    reg.record_failure(SOURCE_ACCEL, "i2c_read_error")
    state = reg.state_of(SOURCE_ACCEL, now_ms=2_000)
    assert state.status is AcquisitionStatus.FAILED
    assert state.last_error == "i2c_read_error"
    # 旧观测仍然可读，只是不能宣称成功
    assert reg.latest(SOURCE_ACCEL) is not None


def test_success_after_failure_recovers():
    reg = ObservationRegistry()
    reg.record_failure(SOURCE_ACCEL, "i2c_read_error")
    reg.ingest(accel_obs(observed_at_ms=9_000))
    state = reg.state_of(SOURCE_ACCEL, now_ms=9_500)
    assert state.status is AcquisitionStatus.SUCCESS


def test_record_failure_requires_reason():
    reg = ObservationRegistry()
    with pytest.raises(DataSourceError, match="明确 reason"):
        reg.record_failure(SOURCE_ACCEL, "")


def test_gnss_no_fix_is_failed_not_device_fault():
    """GNSS 无有效解不能写成设备故障，只能是该来源本次失败。"""
    reg = ObservationRegistry()
    reg.record_failure(SOURCE_LOCATION, "no_fix", observed_at_ms=1_000)
    state = reg.state_of(SOURCE_LOCATION, now_ms=2_000)
    assert state.status is AcquisitionStatus.FAILED
    assert state.last_error == "no_fix"
    assert "device" not in (state.last_error or "")


def test_zero_stale_window_rejected():
    with pytest.raises(DataSourceError):
        ObservationRegistry(stale_after_ms=0)


# ---------------------------------------------------------------- 独立性与当前状态


def test_sources_are_independent():
    reg = ObservationRegistry(stale_after_ms=10_000)
    reg.ingest(accel_obs(observed_at_ms=14_500))
    reg.ingest(
        Observation(
            source=SOURCE_NETWORK,
            source_kind=SourceKind.LIVE,
            observed_at_ms=1_000,
            payload={"online": True},
        )
    )
    snap = reg.snapshot(now_ms=15_000)
    assert snap[SOURCE_ACCEL].status is AcquisitionStatus.SUCCESS
    assert snap[SOURCE_NETWORK].status is AcquisitionStatus.STALE
    assert snap[SOURCE_LOCATION].status is AcquisitionStatus.NOT_ATTEMPTED


def test_accel_alone_never_yields_position():
    reg = ObservationRegistry()
    reg.ingest(accel_obs(observed_at_ms=9_500))
    state = reg.describe_current_state(now_ms=10_000)
    assert state["position_available"] is False
    assert state["position_reason"]
    assert "加速度计" in state["position_reason"]


def test_synthetic_location_not_treated_as_real_position():
    reg = ObservationRegistry()
    reg.ingest(
        Observation(
            source=SOURCE_LOCATION,
            source_kind=SourceKind.SYNTHETIC,
            observed_at_ms=9_500,
            payload={"lat": 0.0, "lon": 0.0},
        )
    )
    state = reg.describe_current_state(now_ms=10_000)
    assert state["position_available"] is False
    assert state["sources"][SOURCE_LOCATION]["source_kind"] == "synthetic"


def test_replay_location_not_treated_as_current_position():
    reg = ObservationRegistry()
    reg.ingest(
        Observation(
            source=SOURCE_LOCATION,
            source_kind=SourceKind.REPLAY,
            observed_at_ms=9_500,
            payload={"lat": 31.2, "lon": 121.5},
        )
    )
    state = reg.describe_current_state(now_ms=10_000)
    assert state["position_available"] is False


def test_live_location_makes_position_available():
    reg = ObservationRegistry()
    reg.ingest(
        Observation(
            source=SOURCE_LOCATION,
            source_kind=SourceKind.LIVE,
            observed_at_ms=9_500,
            payload={"lat": 31.2, "lon": 121.5},
        )
    )
    state = reg.describe_current_state(now_ms=10_000)
    assert state["position_available"] is True
    assert state["position_reason"] is None


def test_stale_live_location_is_not_current_position():
    reg = ObservationRegistry(stale_after_ms=1_000)
    reg.ingest(
        Observation(
            source=SOURCE_LOCATION,
            source_kind=SourceKind.LIVE,
            observed_at_ms=1_000,
            payload={"lat": 31.2, "lon": 121.5},
        )
    )
    state = reg.describe_current_state(now_ms=50_000)
    assert state["position_available"] is False


def test_history_is_append_only():
    reg = ObservationRegistry()
    reg.ingest(accel_obs(observed_at_ms=1_000))
    reg.record_failure(SOURCE_ACCEL, "timeout")
    reg.ingest(accel_obs(observed_at_ms=3_000))
    assert len(reg.history) == 3
    assert [o.error for o in reg.history] == [None, "timeout", None]


def test_time_quality_survives_to_state():
    reg = ObservationRegistry()
    reg.ingest(
        accel_obs(observed_at_ms=1_000, time_quality=TimeQuality.DEVICE_RELATIVE)
    )
    state = reg.state_of(SOURCE_ACCEL, now_ms=2_000)
    assert state.time_quality is TimeQuality.DEVICE_RELATIVE
    assert state.to_dict()["time_quality"] == "device_relative"


def test_default_stale_window_is_documented_constant():
    assert DEFAULT_STALE_AFTER_MS == 60_000


def test_replay_observation_is_never_success_status():
    """回放数据即使在新鲜窗口内也不得判为 success（避免冒充当前状态）。"""
    reg = ObservationRegistry(stale_after_ms=60_000)
    reg.ingest(
        Observation(
            source=SOURCE_LOCATION,
            source_kind=SourceKind.REPLAY,
            observed_at_ms=9_900,
            payload={"lat": 31.2, "lon": 121.5},
        )
    )
    state = reg.state_of(SOURCE_LOCATION, now_ms=10_000)
    assert state.status is AcquisitionStatus.STALE
    assert state.fresh is False
    assert state.source_kind is SourceKind.REPLAY


def test_synthetic_observation_is_never_success_status():
    reg = ObservationRegistry(stale_after_ms=60_000)
    reg.ingest(
        Observation(
            source=SOURCE_ACCEL,
            source_kind=SourceKind.SYNTHETIC,
            observed_at_ms=9_900,
            payload={"accel_x": 1},
        )
    )
    assert reg.state_of(SOURCE_ACCEL, now_ms=10_000).status is AcquisitionStatus.STALE
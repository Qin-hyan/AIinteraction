"""Week 11 上下文组装 — 单元测试（三层 / 冲突 / 缺失 / 边界）。"""

from __future__ import annotations

import pytest

from .context_assembly import (
    RULE_VERSION,
    ContextAssembler,
    occlusion_not_danger,
)
from .observations import (
    SOURCE_ACCEL,
    SOURCE_LOCATION,
    SOURCE_NETWORK,
    Observation,
    ObservationRegistry,
    SourceKind,
)


def reg(stale=10_000):
    return ObservationRegistry(stale_after_ms=stale)


def accel(t=9_000, kind=SourceKind.LIVE):
    return Observation(
        source=SOURCE_ACCEL,
        source_kind=kind,
        observed_at_ms=t,
        payload={"accel_x": 1, "accel_y": 2, "accel_z": 3},
    )


def net(t=9_000):
    return Observation(
        source=SOURCE_NETWORK,
        source_kind=SourceKind.LIVE,
        observed_at_ms=t,
        payload={"reachable": True},
    )


def loc_live(t=9_000):
    return Observation(
        source=SOURCE_LOCATION,
        source_kind=SourceKind.LIVE,
        observed_at_ms=t,
        payload={"lat": 31.2, "lon": 121.5},
    )


# ---------------------------------------------------------------- 三层结构


def test_assembly_has_three_layers_and_rule_version():
    r = reg()
    r.ingest(accel())
    a = ContextAssembler(r).assemble(10_000)
    assert a.rule_version == RULE_VERSION
    assert a.observations["total"] == 1
    assert SOURCE_ACCEL in a.derived
    assert a.facts


def test_every_fact_has_evidence_source():
    r = reg()
    r.ingest(accel())
    r.ingest(net())
    a = ContextAssembler(r).assemble(10_000)
    for f in a.facts:
        assert f.sources, f"事实 {f.key} 缺少证据来源"
        assert f.updated_at_ms is None or isinstance(f.updated_at_ms, int)


def test_explain_returns_known_and_unknown():
    r = reg()
    a = ContextAssembler(r).assemble(1_000)
    e = a.explain()
    assert isinstance(e["known"], list)
    assert isinstance(e["unknown"], list)
    assert e["rule_version"] == RULE_VERSION


# ---------------------------------------------------------------- 惯性


def test_fresh_accel_yields_reading_and_no_position_claim():
    r = reg()
    r.ingest(accel())
    a = ContextAssembler(r).assemble(10_000)
    keys = {f.key for f in a.facts}
    assert "inertial_reading" in keys
    assert "no_position_from_inertia" in keys
    assert "current_position" not in keys


def test_stale_accel_asks_for_recollection_not_fact():
    r = reg(stale=1_000)
    r.ingest(accel(t=1_000))
    a = ContextAssembler(r).assemble(90_000)
    assert any(p.key == "accel_stale" for p in a.pending)
    assert not any(f.key == "inertial_reading" for f in a.facts)


def test_failed_accel_asks_retry():
    r = reg()
    r.record_failure(SOURCE_ACCEL, "i2c_read_error")
    a = ContextAssembler(r).assemble(2_000)
    item = next(p for p in a.pending if p.key == "accel_failed")
    assert "i2c_read_error" in item.reason


def test_not_attempted_accel_is_pending():
    a = ContextAssembler(reg()).assemble(1_000)
    assert any(p.key == "accel_not_attempted" for p in a.pending)


# ---------------------------------------------------------------- 定位边界


def test_no_location_source_never_produces_current_position():
    r = reg()
    a = ContextAssembler(r).assemble(1_000)
    assert not any(f.key == "current_position" for f in a.facts)
    assert any(p.key == "position_unavailable" for p in a.pending)


def test_replay_location_is_sample_not_current():
    r = reg()
    r.ingest(
        Observation(
            source=SOURCE_LOCATION,
            source_kind=SourceKind.REPLAY,
            observed_at_ms=9_000,
            payload={"lat": 31.2, "lon": 121.5},
        )
    )
    a = ContextAssembler(r).assemble(10_000)
    assert not any(f.key == "current_position" for f in a.facts)
    assert any(f.key == "historical_position_sample" for f in a.facts)
    assert any(p.key == "position_not_current" for p in a.pending)


def test_synthetic_location_is_sample_not_current():
    r = reg()
    r.ingest(
        Observation(
            source=SOURCE_LOCATION,
            source_kind=SourceKind.SYNTHETIC,
            observed_at_ms=9_000,
            payload={"lat": 0.0, "lon": 0.0},
        )
    )
    a = ContextAssembler(r).assemble(10_000)
    assert not any(f.key == "current_position" for f in a.facts)


def test_live_fresh_location_is_current_position():
    r = reg()
    r.ingest(loc_live())
    a = ContextAssembler(r).assemble(10_000)
    assert any(f.key == "current_position" for f in a.facts)


def test_stale_live_location_not_current():
    r = reg(stale=1_000)
    r.ingest(loc_live(t=1_000))
    a = ContextAssembler(r).assemble(90_000)
    assert not any(f.key == "current_position" for f in a.facts)
    assert any(p.key == "location_stale" for p in a.pending)


def test_location_failure_is_not_device_fault():
    r = reg()
    r.record_failure(SOURCE_LOCATION, "no_fix")
    a = ContextAssembler(r).assemble(2_000)
    item = next(p for p in a.pending if p.key == "location_failed")
    assert "不等于设备故障" in item.reason


# ---------------------------------------------------------------- 冲突


def test_network_online_but_location_not_updated_is_conflict():
    r = reg()
    r.ingest(net())
    a = ContextAssembler(r).assemble(10_000)
    assert any(c.key == "network_online_location_not_updated" for c in a.conflicts)


def test_no_conflict_when_both_fresh():
    r = reg()
    r.ingest(net())
    r.ingest(loc_live())
    a = ContextAssembler(r).assemble(10_000)
    assert not any(c.key == "network_online_location_not_updated" for c in a.conflicts)


def test_network_unreachable_states_fact_and_retry():
    r = reg()
    r.record_failure(SOURCE_NETWORK, "device_unreachable")
    a = ContextAssembler(r).assemble(2_000)
    assert any(f.key == "network_unreachable" for f in a.facts)
    assert any(p.key == "network_retry" for p in a.pending)


# ---------------------------------------------------------------- 遮挡 ≠ 危险


def test_occlusion_is_not_danger():
    f = occlusion_not_danger(True)
    assert "危险" in f.statement
    assert f.detail["danger_assessed"] is False
    assert "不代表存在危险" in f.statement


def test_clear_view_has_no_danger_claim():
    f = occlusion_not_danger(False)
    assert f.detail["danger_assessed"] is False


# ---------------------------------------------------------------- 序列化


def test_to_dict_is_json_safe():
    import json

    r = reg()
    r.ingest(accel())
    a = ContextAssembler(r).assemble(10_000)
    dumped = json.dumps(a.to_dict(), ensure_ascii=False)
    assert RULE_VERSION in dumped


def test_window_ms_validation():
    with pytest.raises(ValueError):
        ContextAssembler(reg(), window_ms=0)
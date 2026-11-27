"""Week 13 能力路由 — 单元测试（运行位置 / 离线降级 / 诚实标注）。"""

from __future__ import annotations

import pytest

from .capability_router import (
    Capability,
    CapabilityRouter,
    CapabilityStatus,
    RuntimeLocation,
)


def caps() -> list[Capability]:
    return [
        Capability(
            name="button_feedback",
            location=RuntimeLocation.DEVICE,
            verified_on_device=True,
            note="实体按键 + LED 反馈",
        ),
        Capability(
            name="sensor_collect",
            location=RuntimeLocation.DEVICE,
            verified_on_device=True,
        ),
        Capability(
            name="dbcnn_quality",
            location=RuntimeLocation.NEAR_EDGE_PC,
            status=CapabilityStatus.DEGRADED,
            note="阈值未标定",
        ),
        Capability(
            name="asr",
            location=RuntimeLocation.NEAR_EDGE_PC,
        ),
        Capability(
            name="llm_nlu",
            location=RuntimeLocation.CLOUD,
            requires_network=True,
        ),
    ]


def router() -> CapabilityRouter:
    return CapabilityRouter(caps())


# ------------------------------------------------------------- 位置与标注


def test_location_table_lists_all_capabilities():
    table = router().location_table()
    assert len(table) == 5
    assert all("location_label" in row for row in table)


def test_cloud_capability_must_require_network():
    with pytest.raises(ValueError, match="requires_network"):
        Capability(name="x", location=RuntimeLocation.CLOUD, requires_network=False)


def test_device_verified_requires_device_location():
    with pytest.raises(ValueError, match="近端边缘"):
        Capability(
            name="x",
            location=RuntimeLocation.NEAR_EDGE_PC,
            verified_on_device=True,
        )


def test_device_verified_list_only_contains_real_device_caps():
    r = router()
    assert set(r.device_verified()) == {"button_feedback", "sensor_collect"}


def test_near_edge_only_excludes_cloud_and_device():
    only = router().near_edge_only()
    assert "dbcnn_quality" in only and "asr" in only
    assert "llm_nlu" not in only
    assert "button_feedback" not in only


def test_duplicate_capability_rejected():
    c = Capability(name="a", location=RuntimeLocation.DEVICE)
    with pytest.raises(ValueError, match="重名"):
        CapabilityRouter([c, c])


def test_unknown_capability_raises():
    with pytest.raises(KeyError):
        router().get("nope")


# ------------------------------------------------------------- 离线降级


def test_offline_blocks_network_capability_with_message():
    av = router().available(online=False)
    blocked = {b["name"]: b for b in av["blocked"]}
    assert "llm_nlu" in blocked
    assert blocked["llm_nlu"]["blocked_reason"] == "network_offline"
    assert "本地能力仍可继续" in blocked["llm_nlu"]["user_message"]


def test_offline_keeps_local_capabilities_usable():
    av = router().available(online=False)
    usable = {u["name"] for u in av["usable"]}
    assert {"button_feedback", "sensor_collect", "dbcnn_quality", "asr"} <= usable


def test_online_allows_cloud_capability():
    av = router().available(online=True)
    usable = {u["name"] for u in av["usable"]}
    assert "llm_nlu" in usable


def test_degraded_capability_stays_usable_with_status():
    av = router().available(online=True)
    row = next(u for u in av["usable"] if u["name"] == "dbcnn_quality")
    assert row["status"] == "degraded"
    assert row["note"]


def test_unavailable_capability_is_blocked_even_online():
    r = CapabilityRouter(
        [Capability(name="tts", location=RuntimeLocation.NEAR_EDGE_PC, status=CapabilityStatus.UNAVAILABLE)]
    )
    av = r.available(online=True)
    assert av["usable"] == []
    assert av["blocked"][0]["blocked_reason"] == "capability_unavailable"


# ------------------------------------------------------------- 汇总


def test_status_summary_declares_near_edge_caveat():
    s = router().status_summary(online=False)
    assert "不能当作目标设备端部署完成" in s["note"]
    assert s["blocked_count"] == 1
    assert set(s["device_verified"]) == {"button_feedback", "sensor_collect"}

def test_status_summary_online_counts():
    s = router().status_summary(online=True)
    assert s["blocked_count"] == 0
    assert s["usable_count"] == 5
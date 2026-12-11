"""Week 10 多源观测服务 — HTTP 与采集层测试。

只验证可离线确认的行为：路由、状态码、来源血统强制、位置不可用、
观测/接收时间分离、设备不可达时不伪造数据、CORS 白名单与回环绑定限制。
真机链路需设备连接后单独验收。
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

import pytest

from .observations_server import (
    ObservationsService,
    accel_observation_from_device,
    allowed_origin,
    create_server,
    network_reachability_observation,
)
from .observations import SOURCE_ACCEL, SOURCE_LOCATION, SOURCE_NETWORK, DataSourceError, SourceKind


@pytest.fixture()
def running_server():
    service = ObservationsService(device_url="", now_ms=100_000)
    server = create_server("127.0.0.1", 0, service)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        yield f"http://{host}:{port}", service
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def get_json(url: str, *, headers: dict | None = None):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=5) as resp:  # noqa: S310
        return resp.status, json.loads(resp.read().decode("utf-8")), dict(resp.headers)


def post_json(url: str, payload) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, method="POST", headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:  # noqa: S310
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


# ------------------------------------------------------------------ 服务层


def test_service_state_reports_position_unavailable_without_location():
    svc = ObservationsService(now_ms=10_000)
    state = svc.state()
    assert state["position_available"] is False
    assert state["position_reason"]
    assert state["sources"][SOURCE_ACCEL]["status"] == "not_attempted"
    assert state["now_ms"] == 10_000


def test_sources_endpoint_shape():
    svc = ObservationsService(now_ms=5_000)
    data = svc.sources()
    assert set(data["sources"]) == {SOURCE_ACCEL, SOURCE_NETWORK, SOURCE_LOCATION}
    assert data["sources"][SOURCE_NETWORK]["status"] == "not_attempted"


def test_ingest_requires_explicit_source_kind():
    svc = ObservationsService(now_ms=1_000)
    with pytest.raises(DataSourceError, match="source_kind"):
        svc.ingest_payload({"source": SOURCE_ACCEL, "payload": {"accel_x": 1}})


def test_ingest_rejects_unknown_kind():
    svc = ObservationsService(now_ms=1_000)
    with pytest.raises(DataSourceError, match="未知 source_kind"):
        svc.ingest_payload(
            {"source": SOURCE_ACCEL, "source_kind": "guess", "payload": {}}
        )


def test_replay_location_does_not_enable_position():
    svc = ObservationsService(now_ms=10_000)
    svc.ingest_payload(
        {
            "source": SOURCE_LOCATION,
            "source_kind": "replay",
            "observed_at_ms": 9_000,
            "payload": {"lat": 31.2, "lon": 121.5},
        }
    )
    state = svc.state()
    assert state["position_available"] is False
    assert state["sources"][SOURCE_LOCATION]["source_kind"] == "replay"


def test_synthetic_location_does_not_enable_position():
    svc = ObservationsService(now_ms=10_000)
    svc.ingest_payload(
        {
            "source": SOURCE_LOCATION,
            "source_kind": "synthetic",
            "observed_at_ms": 9_000,
            "payload": {"lat": 0.0, "lon": 0.0},
        }
    )
    assert svc.state()["position_available"] is False


def test_accel_cannot_carry_position_via_api():
    svc = ObservationsService(now_ms=1_000)
    with pytest.raises(DataSourceError, match="位置字段"):
        svc.ingest_payload(
            {
                "source": SOURCE_ACCEL,
                "source_kind": "live",
                "payload": {"accel_x": 1, "lat": 31.2},
            }
        )


# ------------------------------------------------------------------ 采集层


def test_device_payload_maps_to_relative_time_obs():
    obs = accel_observation_from_device(
        {"accel_x": 1, "accel_y": 2, "accel_z": 3, "observed_ms": 500, "record_id": "r1"},
        now_ms=9_000,
    )
    assert obs.source == SOURCE_ACCEL
    assert obs.source_kind is SourceKind.LIVE
    assert obs.observed_at_ms == 500
    assert obs.received_at_ms == 9_000
    assert obs.time_quality.value == "device_relative"
    assert obs.payload["accel_x"] == 1
    assert obs.record_id == "r1"


def test_device_payload_without_accel_is_failure_not_fabrication():
    obs = accel_observation_from_device({"error": "sensor_absent"}, now_ms=1_000)
    assert obs.ok is False
    assert obs.error


def test_device_source_replay_maps_to_replay_provenance():
    """设备侧 replay 语义必须在适配层映射为 replay，不得当成 live。"""
    obs = accel_observation_from_device(
        {"accel_x": 1, "accel_y": 2, "accel_z": 3, "observed_ms": 10, "source": "replay"},
        now_ms=1_000,
    )
    assert obs.source_kind is SourceKind.REPLAY


def test_device_source_cadence_stays_live():
    obs = accel_observation_from_device(
        {"accel_x": 1, "accel_y": 2, "accel_z": 3, "observed_ms": 10, "source": "cadence"},
        now_ms=1_000,
    )
    assert obs.source_kind is SourceKind.LIVE


def test_non_mapping_device_payload_rejected():
    with pytest.raises(DataSourceError):
        accel_observation_from_device([], now_ms=1_000)  # type: ignore[arg-type]


def test_network_unreachable_is_failed_observation():
    obs = network_reachability_observation(reachable=False, now_ms=1_000, detail="timeout")
    assert obs.ok is False
    assert obs.error == "timeout"


def test_network_reachable_is_live_success():
    obs = network_reachability_observation(reachable=True, now_ms=1_000)
    assert obs.ok and obs.source_kind is SourceKind.LIVE


def test_poll_without_device_url_records_nothing():
    svc = ObservationsService(device_url="", now_ms=1_000)
    assert svc.poll_device() == []
    assert svc.registry.history == ()


def test_poll_unreachable_device_records_network_failure_only():
    svc = ObservationsService(device_url="http://127.0.0.1:1", now_ms=1_000)
    results = svc.poll_device()
    assert len(results) == 1
    assert results[0]["source"] == SOURCE_NETWORK
    assert results[0]["ok"] is False
    # 不得凭空产生惯性观测
    assert svc.registry.latest(SOURCE_ACCEL) is None


# ------------------------------------------------------------------ HTTP 层


def test_index_serves_html(running_server):
    base, _ = running_server
    with urllib.request.urlopen(base + "/", timeout=5) as resp:  # noqa: S310
        body = resp.read().decode("utf-8")
        assert resp.status == 200
        assert "text/html" in resp.headers["Content-Type"]
    assert "多源观测状态" in body
    assert "/api/observations/state" in body


def test_health_endpoint(running_server):
    base, _ = running_server
    status, data, _ = get_json(base + "/health")
    assert status == 200
    assert data["status"] == "ok"
    assert data["device_url_configured"] is False


def test_state_route_returns_position_unavailable(running_server):
    base, _ = running_server
    status, data, _ = get_json(base + "/api/observations/state")
    assert status == 200
    assert data["position_available"] is False


def test_ingest_post_then_state_reflects_it(running_server):
    base, _ = running_server
    code, body = post_json(
        base + "/api/observations/ingest",
        {
            "source": SOURCE_ACCEL,
            "source_kind": "live",
            "observed_at_ms": 99_000,
            "payload": {"accel_x": 5, "accel_y": 6, "accel_z": 7},
        },
    )
    assert code == 201
    assert body["source_kind"] == "live"

    _, state, _ = get_json(base + "/api/observations/state")
    assert state["sources"][SOURCE_ACCEL]["status"] == "success"
    assert state["sources"][SOURCE_ACCEL]["data_age_ms"] == 1_000


def test_ingest_missing_kind_is_400(running_server):
    base, _ = running_server
    code, body = post_json(
        base + "/api/observations/ingest",
        {"source": SOURCE_ACCEL, "payload": {"accel_x": 1}},
    )
    assert code == 400
    assert body["error"] == "invalid_observation"


def test_ingest_invalid_json_is_400(running_server):
    base, _ = running_server
    req = urllib.request.Request(
        base + "/api/observations/ingest",
        data=b"{not json",
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as exc:
        urllib.request.urlopen(req, timeout=5)  # noqa: S310
    assert exc.value.code == 400
    assert json.loads(exc.value.read().decode())["error"] == "invalid_json"


def test_post_unknown_path_is_404(running_server):
    base, _ = running_server
    code, body = post_json(base + "/api/nope", {})
    assert code == 404
    assert body["error"] == "not_found"


def test_get_unknown_path_is_404(running_server):
    base, _ = running_server
    with pytest.raises(urllib.error.HTTPError) as exc:
        urllib.request.urlopen(base + "/api/nope", timeout=5)  # noqa: S310
    assert exc.value.code == 404


def test_options_preflight_returns_204(running_server):
    base, _ = running_server
    req = urllib.request.Request(base + "/api/observations/state", method="OPTIONS")
    with urllib.request.urlopen(req, timeout=5) as resp:  # noqa: S310
        assert resp.status == 204


# ------------------------------------------------------------------ 安全边界


def test_origin_allowlist_echoes_loopback_and_private_lan_only():
    """2026-11-28 起有意放开私网来源。

    原因：设备内置仪表盘的页面来源是设备自己的局域网 IP
    （例如 http://172.28.116.63），浏览器跨源访问本机服务必须被允许，
    否则「单一工作台」无法从 8095 取数。公网与非 http(s) 仍然拒绝。
    """
    assert allowed_origin("http://127.0.0.1:8080") == "http://127.0.0.1:8080"
    assert allowed_origin("http://localhost:3000") == "http://localhost:3000"
    assert allowed_origin("http://192.168.1.50:8080") == "http://192.168.1.50:8080"
    assert allowed_origin("http://172.28.116.63") == "http://172.28.116.63"
    assert allowed_origin("http://evil.example.com") is None
    assert allowed_origin("https://8.8.8.8") is None
    assert allowed_origin("null") is None
    assert allowed_origin(None) is None


def test_cors_header_only_for_loopback_origin(running_server):
    base, _ = running_server
    _, _, headers = get_json(
        base + "/api/observations/state", headers={"Origin": "http://127.0.0.1:8080"}
    )
    assert headers.get("Access-Control-Allow-Origin") == "http://127.0.0.1:8080"
    assert headers.get("Access-Control-Allow-Origin") != "*"

    _, _, headers2 = get_json(
        base + "/api/observations/state", headers={"Origin": "http://evil.example.com"}
    )
    assert "Access-Control-Allow-Origin" not in headers2


def test_non_loopback_bind_rejected():
    with pytest.raises(ValueError, match="回环"):
        create_server("0.0.0.0", 0)


def test_private_network_access_header_echoed_for_loopback(running_server):
    base, _ = running_server
    _, _, headers = get_json(
        base + "/api/observations/state",
        headers={
            "Origin": "http://127.0.0.1:8080",
            "Access-Control-Request-Private-Network": "true",
        },
    )
    assert headers.get("Access-Control-Allow-Private-Network") == "true"

def test_context_route_exposes_three_layers(running_server):
    base, _ = running_server
    status, data, _ = get_json(base + "/api/context")
    assert status == 200
    assert data["rule_version"].startswith("w11-rules")
    assert "observations" in data and "derived" in data
    assert "explain" in data and "known" in data["explain"]
    # 无定位源时不得出现当前位置事实
    assert not any(f["key"] == "current_position" for f in data["facts"])


def test_context_route_after_replay_still_no_current_position(running_server):
    base, _ = running_server
    post_json(
        base + "/api/observations/ingest",
        {
            "source": "location",
            "source_kind": "replay",
            "observed_at_ms": 99_000,
            "payload": {"lat": 31.2, "lon": 121.5},
        },
    )
    _, data, _ = get_json(base + "/api/context")
    assert not any(f["key"] == "current_position" for f in data["facts"])
    assert any(f["key"] == "historical_position_sample" for f in data["facts"])

def test_capabilities_route_offline_blocks_cloud(running_server):
    """无网络源观测时视为离线：云端能力被阻断，本地能力仍可用。"""
    base, _ = running_server
    status, data, _ = get_json(base + "/api/capabilities")
    assert status == 200
    assert data["online"] is False
    blocked = {b["name"] for b in data["blocked"]}
    assert "llm_nlu" in blocked
    usable = {u["name"] for u in data["usable"]}
    assert "dbcnn_vision" in usable and "asr_whisper" in usable


def test_capabilities_route_declares_near_edge_caveat(running_server):
    base, _ = running_server
    _, data, _ = get_json(base + "/api/capabilities")
    assert "不能当作目标设备端部署完成" in data["summary"]["note"]
    assert "dbcnn_vision" in data["summary"]["near_edge_only"]
    # 云端能力不属于「近端边缘」，应被排除
    assert "llm_nlu" not in data["summary"]["near_edge_only"]
    assert "sensor_collect" in data["summary"]["device_verified"]


def test_capabilities_online_after_network_observation(running_server):
    base, _ = running_server
    post_json(
        base + "/api/observations/ingest",
        {"source": "network", "source_kind": "live", "observed_at_ms": 99_000,
         "payload": {"reachable": True}},
    )
    _, data, _ = get_json(base + "/api/capabilities")
    assert data["online"] is True

def test_oversized_body_rejected_without_connection_abort(running_server):
    """回归：早期实现在未读请求体时就响应并关闭连接，Windows 下客户端会收到 RST。

    现在统一先排空请求体，超大请求应稳定返回 400 而不是抛 ConnectionAbortedError。
    """
    base, _ = running_server
    big = json.dumps({"source": "accel", "source_kind": "live", "payload": {"x": "a" * (300 * 1024)}})
    req = urllib.request.Request(
        base + "/api/observations/ingest",
        data=big.encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310
            code = resp.status
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        code = exc.code
        body = json.loads(exc.read().decode("utf-8"))
    assert code == 400
    assert body["error"] == "invalid_observation"


def test_404_post_with_body_does_not_abort(running_server):
    """回归：带请求体的 404 响应不得导致客户端连接被重置。"""
    base, _ = running_server
    for _ in range(5):
        code, body = post_json(base + "/api/nope", {"k": "v" * 1000})
        assert code == 404
        assert body["error"] == "not_found"

def test_weeks_route_lists_all_18(running_server):
    base, _ = running_server
    status, data, _ = get_json(base + "/api/weeks")
    assert status == 200
    assert data["total"] == 18
    weeks = [w["week"] for w in data["weeks"]]
    assert weeks == list(range(1, 19))
    # 每周必须有四维度状态
    for w in data["weeks"]:
        assert w["dev"] and w["test"] and w["human"] and w["git"]
    # 不得把未完成的人工验收写成 PASS
    assert any(w["human"] == "NOT_VERIFIED" for w in data["weeks"])
    assert "PARTIALLY_ACCEPTED" in data["caveat"]


def test_weeks_route_reports_snapshot_provenance(running_server):
    """18 周总览来自生成快照，必须带来源与生成时间，不得伪装成运行时测量。"""
    base, _ = running_server
    _, data, _ = get_json(base + "/api/weeks")
    assert data["available"] is True
    assert data["source"].endswith("STATUS.md")
    assert data["generated_at"]
    assert "不是运行时测量" in data["provenance"]
    for w in data["weeks"]:
        assert set(w) >= {"week", "title", "dev", "test", "human", "git"}


def test_private_lan_origin_is_allowed():
    """设备页面来源是局域网 IP，必须允许，否则仪表盘无法取数。"""
    from .observations_server import allowed_origin

    assert allowed_origin("http://172.28.116.63") == "http://172.28.116.63"
    assert allowed_origin("http://192.168.1.50") == "http://192.168.1.50"
    assert allowed_origin("http://10.0.0.5:8090") == "http://10.0.0.5:8090"
    # 公网仍必须拒绝
    assert allowed_origin("http://evil.example.com") is None
    assert allowed_origin("https://8.8.8.8") is None

# ------------------------------------------------------------------ Week 12/14/15 可操作能力


def test_prefs_initial_state(running_server):
    base, _ = running_server
    status, data, _ = get_json(base + "/api/prefs")
    assert status == 200
    assert data["version"] >= 1
    assert data["prefs"] == {}
    assert "不做在线学习" in data["note"]


def test_prefs_action_ignore_sets_cooldown(running_server):
    base, _ = running_server
    code, body = post_json(
        base + "/api/prefs/action",
        {"action": "ignore", "source": "vision", "reason": "low_detail"},
    )
    assert code == 200
    assert body["action"] == "ignore"
    assert body["before"]["ignore_cooldown_until_ms"] is None
    assert body["after"]["ignore_cooldown_until_ms"] is not None


def test_prefs_action_rejects_unknown(running_server):
    base, _ = running_server
    code, body = post_json(
        base + "/api/prefs/action", {"action": "learn", "source": "v", "reason": "r"}
    )
    assert code == 400
    assert body["error"] == "invalid_operation"


def test_prefs_action_requires_fields(running_server):
    base, _ = running_server
    code, body = post_json(base + "/api/prefs/action", {"action": "ignore"})
    assert code == 400


def test_prefs_rollback_restores(running_server):
    base, _ = running_server
    _, st, _ = get_json(base + "/api/prefs")
    v0 = st["version"]
    post_json(base + "/api/prefs/action",
              {"action": "ignore", "source": "vision", "reason": "low_detail"})
    code, body = post_json(base + "/api/prefs/rollback", {"version": v0})
    assert code == 200
    assert body["prefs"] == {}


def test_prefs_check_dedup_then_cooldown(running_server):
    base, _ = running_server
    # 第一次允许
    _, d1 = post_json(base + "/api/prefs/check",
                      {"event_id": "e1", "source": "vision", "reason": "low_detail"})
    assert d1["remind"] is True
    # 同一事件重复 → 去重
    _, d2 = post_json(base + "/api/prefs/check",
                      {"event_id": "e1", "source": "vision", "reason": "low_detail"})
    assert d2["remind"] is False and d2["suppressed_by"] == "dedup"
    # 新事件但已忽略 → 冷却
    post_json(base + "/api/prefs/action",
              {"action": "ignore", "source": "vision", "reason": "low_detail"})
    _, d3 = post_json(base + "/api/prefs/check",
                      {"event_id": "e2", "source": "vision", "reason": "low_detail"})
    assert d3["remind"] is False and d3["suppressed_by"] == "cooldown"


def test_queue_enqueue_then_offline_flush(running_server):
    base, _ = running_server
    code, body = post_json(base + "/api/queue/enqueue", {"count": 2})
    assert code == 200 and len(body["added"]) == 2
    _, flush = post_json(base + "/api/queue/flush", {"online": False})
    assert flush["sent"] == 0 and flush["pending"] >= 2
    _, st, _ = get_json(base + "/api/queue")
    assert st["user_status"]["received"] == 0
    assert "本地保存不代表远端已收到" in st["user_status"]["caveat"]


def test_queue_online_flush_marks_received(running_server):
    base, _ = running_server
    post_json(base + "/api/queue/enqueue", {"count": 1})
    _, flush = post_json(base + "/api/queue/flush", {"online": True})
    assert flush["sent"] >= 1
    _, st, _ = get_json(base + "/api/queue?online=true")
    assert st["user_status"]["received"] >= 1


def test_tasks_submit_cancel_and_late_result(running_server):
    base, _ = running_server
    _, sub = post_json(base + "/api/tasks/submit", {"request_id": "r-test", "ttl_ms": 60000})
    assert sub["created"] is True
    _, cancel = post_json(base + "/api/tasks/action",
                          {"request_id": "r-test", "action": "cancel"})
    assert cancel["task"]["state"] == "cancelled"
    # 迟到结果不得复活
    _, late = post_json(base + "/api/tasks/action",
                        {"request_id": "r-test", "action": "complete"})
    assert late["accepted"] is False
    assert late["task"]["state"] == "cancelled"


def test_tasks_timeout_then_complete_allowed(running_server):
    base, _ = running_server
    post_json(base + "/api/tasks/submit", {"request_id": "r2"})
    post_json(base + "/api/tasks/action", {"request_id": "r2", "action": "timeout"})
    _, done = post_json(base + "/api/tasks/action",
                        {"request_id": "r2", "action": "complete"})
    assert done["accepted"] is True
    assert done["task"]["state"] == "completed"


def test_tasks_sweep_expired(running_server):
    base, _ = running_server
    post_json(base + "/api/tasks/submit", {"request_id": "r3", "ttl_ms": 1})
    code, body = post_json(base + "/api/tasks/sweep", {})
    assert code == 200
    assert "expired" in body


def test_vps_console_origin_is_explicitly_allowed():
    """VPS 页面（公网来源）需被显式放行，否则在本机打开时无法调用 8095。"""
    from .observations_server import EXTRA_ALLOWED_ORIGINS, allowed_origin

    assert "http://123.58.43.162" in EXTRA_ALLOWED_ORIGINS
    assert allowed_origin("http://123.58.43.162") == "http://123.58.43.162"
    # 其他公网来源仍然拒绝
    assert allowed_origin("http://8.8.4.4") is None
    assert allowed_origin("http://evil.example.com") is None

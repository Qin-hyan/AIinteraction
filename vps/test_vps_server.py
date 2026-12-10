"""Unit/integration tests for the VPS backend (``vps/server.py``).

The server is stdlib-only and resolves its data directory at import time, so the
temp directory must be set in the environment *before* the import below.
No network access and no credentials are involved.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import urllib.error
import urllib.request

import pytest

_TMP_DATA = tempfile.mkdtemp(prefix="vps-test-")
os.environ["DATA_DIR"] = _TMP_DATA

from . import server  # noqa: E402  (import after DATA_DIR is set)


@pytest.fixture(scope="module")
def base_url():
    server.init_db()
    from http.server import ThreadingHTTPServer

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    httpd.daemon_threads = True
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def _request(base: str, method: str, path: str, body=None):
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw.decode("utf-8")) if raw else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            payload = {}
        return exc.code, payload


# ---------------------------------------------------------------- health


def test_health_reports_ok_and_writable_data_dir(base_url):
    status, body = _request(base_url, "GET", "/api/health")
    assert status == 200
    assert body["ok"] is True
    assert body["version"] == server.APP_VERSION
    assert os.path.normcase(body["data_dir"]) == os.path.normcase(_TMP_DATA)


# ---------------------------------------------------------------- ingest


def test_ingest_stores_observation_and_returns_id(base_url):
    status, body = _request(base_url, "POST", "/api/observations", {
        "device_id": "esp32s3-eye-wk01",
        "source": "live",
        "record_id": "rec-1",
        "observed_ms": 123456,
        "time_quality": "device_relative",
        "payload": {"accel_x": 1.5, "accel_y": -2.0, "accel_z": 1002.0},
    })
    assert status == 201
    assert isinstance(body["id"], int)
    assert isinstance(body["received_ms"], int)


def test_latest_keeps_original_observation_time(base_url):
    """接收时间不能覆盖观测时间：补传数据仍按原观测时间解释。"""
    _request(base_url, "POST", "/api/observations", {
        "device_id": "dev-time",
        "source": "live",
        "observed_ms": 111,
        "payload": {"v": 1},
    })
    status, body = _request(base_url, "GET", "/api/observations/latest?device_id=dev-time")
    assert status == 200
    obs = body["observation"]
    assert obs["observed_ms"] == 111
    assert obs["received_ms"] > 111


def test_payload_is_stored_as_json_text(base_url):
    _request(base_url, "POST", "/api/observations", {
        "device_id": "dev-payload", "source": "live", "payload": {"a": [1, 2, 3]},
    })
    _, body = _request(base_url, "GET", "/api/observations/latest?device_id=dev-payload")
    stored = json.loads(body["observation"]["payload"])
    assert stored == {"a": [1, 2, 3]}


def test_devices_summary_counts_per_device(base_url):
    _request(base_url, "POST", "/api/observations",
             {"device_id": "dev-count", "source": "live", "payload": {}})
    _request(base_url, "POST", "/api/observations",
             {"device_id": "dev-count", "source": "live", "payload": {}})
    status, body = _request(base_url, "GET", "/api/devices")
    assert status == 200
    counts = {d["device_id"]: d["observations"] for d in body["devices"]}
    assert counts.get("dev-count") == 2


# ---------------------------------------------------------------- validation


@pytest.mark.parametrize("bad", [
    {"source": "live"},                                  # device_id 缺失
    {"device_id": "", "source": "live"},                 # device_id 空
    {"device_id": "d"},                                  # source 缺失
    {"device_id": "d", "source": "live", "payload": 5},  # payload 类型错误
    {"device_id": "d", "source": "live", "observed_ms": "abc"},
])
def test_invalid_ingest_rejected_with_400(base_url, bad):
    status, body = _request(base_url, "POST", "/api/observations", bad)
    assert status == 400
    assert body["ok"] is False


def test_unknown_path_returns_404(base_url):
    status, body = _request(base_url, "GET", "/api/does-not-exist")
    assert status == 404
    assert body["error"] == "not_found"


def test_latest_for_unknown_device_returns_no_data(base_url):
    status, body = _request(base_url, "GET", "/api/observations/latest?device_id=ghost")
    assert status == 404
    assert body["error"] == "no_data"


# ---------------------------------------------------------------- request scaffold (week 02)


def test_request_lifecycle_submitted_then_completed_by_observation(base_url):
    status, created = _request(base_url, "POST", "/api/requests",
                               {"device_id": "esp32s3-eye-wk01", "request_id": "req-life-1"})
    assert status == 201
    assert created["status"] == "submitted"

    status, state = _request(base_url, "GET", "/api/requests/req-life-1")
    assert status == 200
    assert state["request"]["status"] == "submitted"

    # 设备带回与该请求号关联的观测 → 请求完成
    _request(base_url, "POST", "/api/observations", {
        "device_id": "esp32s3-eye-wk01",
        "source": "live",
        "request_id": "req-life-1",
        "record_id": "rec-ack-1",
        "payload": {"accel_x": 0},
    })
    status, state2 = _request(base_url, "GET", "/api/requests/req-life-1")
    assert state2["request"]["status"] == "completed"


def test_duplicate_request_id_rejected(base_url):
    _request(base_url, "POST", "/api/requests", {"device_id": "d", "request_id": "req-dup"})
    status, body = _request(base_url, "POST", "/api/requests",
                            {"device_id": "d", "request_id": "req-dup"})
    assert status == 400
    assert body["ok"] is False


def test_unknown_request_returns_404(base_url):
    status, _ = _request(base_url, "GET", "/api/requests/req-missing")
    assert status == 404


# ---------------------------------------------------------------- html page


def test_index_page_is_the_single_console(base_url):
    """唯一入口：全部板块、只连 VPS（不得依赖本机 127.0.0.1）。"""
    with urllib.request.urlopen(base_url + "/", timeout=8) as resp:
        html = resp.read().decode("utf-8")
    assert resp.status == 200
    for tab in ("总览", "实时数据", "图像与视觉", "语音", "多源观测", "18 周",
                "交互能力", "实体求助", "观测数据"):
        assert tab in html, f"缺少板块: {tab}"
    # 页面在 /groups/<账号>/ 子路径下 → 接口用相对路径
    assert "jget('api/health')" in html
    assert "fetch('/api/" not in html, "不得对本站使用根路径 /api/"
    # 关键：页面不得直接访问本机服务
    assert "127.0.0.1" not in html, "页面不得依赖本机地址"
    assert "localhost" not in html

# ---------------------------------------------------------------- hub endpoints


def test_vision_record_roundtrip(base_url):
    status, body = _request(base_url, "POST", "/api/vision/records", {
        "record_id": "vision-test-1", "score": 0.7506, "decision": "needs_review",
        "rule": "low_detail", "source": "local_upload"})
    assert status == 201
    status, data = _request(base_url, "GET", "/api/vision/records?limit=5")
    assert status == 200
    assert any(r["record_id"] == "vision-test-1" for r in data["records"])


def test_vision_record_upsert_is_idempotent(base_url):
    payload = {"record_id": "vision-dup", "score": 0.1, "decision": "unknown", "rule": "too_dark"}
    _request(base_url, "POST", "/api/vision/records", payload)
    payload["score"] = 0.9
    _request(base_url, "POST", "/api/vision/records", payload)
    _, data = _request(base_url, "GET", "/api/vision/records?limit=50")
    rows = [r for r in data["records"] if r["record_id"] == "vision-dup"]
    assert len(rows) == 1 and rows[0]["score"] == 0.9


def test_voice_task_roundtrip(base_url):
    status, _ = _request(base_url, "POST", "/api/voice/tasks", {
        "request_id": "voice-test-1", "state": "completed",
        "asr_text": "查看上次数据", "intent": "query_last", "message": "最近观测 #192"})
    assert status == 201
    _, data = _request(base_url, "GET", "/api/voice/tasks?limit=5")
    row = [t for t in data["tasks"] if t["request_id"] == "voice-test-1"][0]
    assert row["asr_text"] == "查看上次数据"


def test_device_status_latest_per_device(base_url):
    _request(base_url, "POST", "/api/device/status",
             {"device_id": "dev-a", "payload": {"accel_z": 1}})
    _request(base_url, "POST", "/api/device/status",
             {"device_id": "dev-a", "payload": {"accel_z": 2}})
    _, data = _request(base_url, "GET", "/api/device/status")
    rows = [r for r in data["status"] if r["device_id"] == "dev-a"]
    assert len(rows) == 1
    assert json.loads(rows[0]["payload"])["accel_z"] == 2


def test_meta_put_get(base_url):
    status, _ = _request(base_url, "POST", "/api/meta/weeks", {"value": {"weeks": [{"week": 1}]}})
    assert status == 201
    status, data = _request(base_url, "GET", "/api/meta/weeks")
    assert status == 200
    assert data["value"]["weeks"][0]["week"] == 1


def test_meta_unknown_key_404(base_url):
    status, body = _request(base_url, "GET", "/api/meta/nope")
    assert status == 404


def test_command_lifecycle(base_url):
    status, created = _request(base_url, "POST", "/api/commands",
                               {"kind": "voice.start", "args": {}})
    assert status == 201
    cmd_id = created["cmd_id"]

    _, pending = _request(base_url, "GET", "/api/commands/pending")
    assert any(c["cmd_id"] == cmd_id for c in pending["commands"])

    status, done = _request(base_url, "POST", f"/api/commands/{cmd_id}/result",
                            {"ok": True, "result": {"state": "recording"}})
    assert status == 200
    assert done["status"] == "done"

    _, after = _request(base_url, "GET", "/api/commands/pending")
    assert all(c["cmd_id"] != cmd_id for c in after["commands"])


def test_command_result_failure_marks_failed(base_url):
    _, created = _request(base_url, "POST", "/api/commands", {"kind": "camera.capture"})
    cmd_id = created["cmd_id"]
    _request(base_url, "POST", f"/api/commands/{cmd_id}/result",
             {"ok": False, "result": {"error": "device offline"}})
    _, data = _request(base_url, "GET", f"/api/commands/{cmd_id}")
    assert data["command"]["status"] == "failed"


def test_unknown_command_id_404(base_url):
    status, _ = _request(base_url, "GET", "/api/commands/cmd-missing")
    assert status == 404


def test_health_reports_hub_counters(base_url):
    _, d = _request(base_url, "GET", "/api/health")
    for key in ("vision_total", "voice_total", "pending_commands", "devices_total"):
        assert key in d

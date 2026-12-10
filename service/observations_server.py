"""Week 10 — 多源观测状态页与 API（仅标准库）。

把 `observations.ObservationRegistry` 暴露为本地 HTTP 接口与一张自刷新状态页，
用于课程 W10 的交付物「多源状态页 / 采集状态与用户提示对照 / 时间处理测试」。

数据真实性约束（与 W10 领域层一致，不得放宽）：
- 每条观测必须带来源血统 `live` / `replay` / `synthetic`；
- `replay` / `synthetic` 永远不会让位置变成「可用」；
- 本机无 GNSS，`location` 只能来自显式回放，且页面必须显示「位置不可用」；
- 观测时间（`observed_at_ms`）与接收时间（`received_at_ms`）分开呈现，
  数据年龄一律按观测时间计算；
- 采集失败不会被旧观测掩盖。

接口：
    GET  /                    多源状态页（HTML，自动刷新）
    GET  /health              存活与配置
    GET  /api/observations/state    当前状态汇总（含 position_available）
    GET  /api/observations/sources  逐来源状态
    POST /api/observations/ingest   写入一条观测（必须显式给 source_kind）

只监听回环地址；跨源请求按白名单回显 Origin，不使用 `*`。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional

try:  # 作为包导入（pytest）与直接运行两种方式都支持
    from .observations import (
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
    from .week_hub import WeekHub
except ImportError:  # pragma: no cover - 直接执行脚本时
    from observations import (  # type: ignore[no-redef]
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
    from week_hub import WeekHub  # type: ignore[no-redef]

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8095
DEFAULT_DEVICE_URL = ""
DEFAULT_POLL_SECONDS = 10.0
DEFAULT_STALE_AFTER_MS = 60_000


def _is_loopback_host(host: str) -> bool:
    return host in {"127.0.0.1", "::1", "localhost"}


def _is_private_host(host: str) -> bool:
    """RFC1918 / 链路本地地址。设备页面本身来自局域网，必须允许。"""
    import ipaddress

    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    return bool(addr.is_private or addr.is_link_local)


# 显式放行的外部来源（本机服务的白名单）。默认只放行课程 VPS 页面，
# 便于在 VPS 页面上打开时调用本机 127.0.0.1 的服务。
# 可用 PC_EXTRA_ALLOWED_ORIGINS 环境变量覆盖（逗号分隔）。
EXTRA_ALLOWED_ORIGINS = tuple(
    o.strip()
    for o in os.environ.get("PC_EXTRA_ALLOWED_ORIGINS", "http://123.58.43.162").split(",")
    if o.strip()
)

def allowed_origin(origin: Optional[str]) -> Optional[str]:
    """只回显回环或私网来源；不返回 `*`。

    设备内置仪表盘的页面来源是设备自己的局域网 IP（如 http://172.28.116.63），
    它需要跨源访问本机服务，因此必须允许私网字面量；公网来源一律拒绝。
    """
    if not origin or origin == "null":
        return None
    try:
        from urllib.parse import urlsplit

        parts = urlsplit(origin)
    except ValueError:
        return None
    if parts.scheme not in {"http", "https"}:
        return None
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        return None
    host = (parts.hostname or "").lower()
    if origin in EXTRA_ALLOWED_ORIGINS:
        return origin
    if _is_loopback_host(host) or _is_private_host(host):
        return origin
    return None


# --------------------------------------------------------------------------- #
# 采集：把外部来源转成 Observation
# --------------------------------------------------------------------------- #


def accel_observation_from_device(
    payload: dict[str, Any], *, now_ms: int
) -> Observation:
    """把设备 `/api/observation/last` 的结果转成惯性观测。

    设备给出的 `observed_ms` 是设备相对时间（开机毫秒），因此时间质量记为
    `device_relative`，并如实保留接收时间。
    """
    if not isinstance(payload, dict):
        raise DataSourceError("设备返回不是 JSON 对象")

    observed = payload.get("observed_ms")
    if not isinstance(observed, int) or observed < 0:
        observed = None

    has_accel = all(
        isinstance(payload.get(k), (int, float)) for k in ("accel_x", "accel_y", "accel_z")
    )
    if not has_accel:
        return Observation(
            source=SOURCE_ACCEL,
            source_kind=SourceKind.LIVE,
            observed_at_ms=observed,
            received_at_ms=now_ms,
            payload={},
            error=str(payload.get("error") or "device_no_accel"),
        )

    # 设备侧来源语义 live/cadence/none → 统一血统。cadence（周期采样）仍是实时数据。
    raw_source = str(payload.get("source") or "").strip().lower()
    kind = SourceKind.REPLAY if raw_source in {"replay", "replayed", "history"} else SourceKind.LIVE

    return Observation(
        source=SOURCE_ACCEL,
        source_kind=kind,
        observed_at_ms=observed,
        received_at_ms=now_ms,
        time_quality=TimeQuality.DEVICE_RELATIVE,
        payload={
            "accel_x": payload.get("accel_x"),
            "accel_y": payload.get("accel_y"),
            "accel_z": payload.get("accel_z"),
        },
        unit="mg",
        record_id=payload.get("record_id"),
        request_id=payload.get("request_id"),
    )


def network_reachability_observation(
    *, reachable: bool, now_ms: int, detail: str = ""
) -> Observation:
    """网络可达性是一条「此刻探测到」的真实观测，不是设备自报的在线状态。"""
    if reachable:
        return Observation(
            source=SOURCE_NETWORK,
            source_kind=SourceKind.LIVE,
            observed_at_ms=now_ms,
            received_at_ms=now_ms,
            time_quality=TimeQuality.DEVICE_WALL,
            payload={"reachable": True},
        )
    return Observation(
        source=SOURCE_NETWORK,
        source_kind=SourceKind.LIVE,
        observed_at_ms=now_ms,
        received_at_ms=now_ms,
        payload={},
        error=detail or "unreachable",
    )


# --------------------------------------------------------------------------- #
# 服务
# --------------------------------------------------------------------------- #


class ObservationsService:
    """状态与采集的持有者；与 HTTP 层解耦，便于单元测试。"""

    def __init__(
        self,
        *,
        registry: Optional[ObservationRegistry] = None,
        device_url: str = DEFAULT_DEVICE_URL,
        stale_after_ms: int = DEFAULT_STALE_AFTER_MS,
        now_ms: Optional[int] = None,
    ) -> None:
        self.registry = registry or ObservationRegistry(stale_after_ms=stale_after_ms)
        self.device_url = (device_url or "").rstrip("/")
        self._fixed_now = now_ms
        self.hub = WeekHub()

    def now_ms(self) -> int:
        if self._fixed_now is not None:
            return self._fixed_now
        return int(time.time() * 1000)

    # ---- 写入 ----

    def ingest_payload(self, body: Any) -> dict[str, Any]:
        """处理 POST /api/observations/ingest。要求显式 source_kind。"""
        if not isinstance(body, dict):
            raise DataSourceError("请求体必须是 JSON 对象")

        source = str(body.get("source") or "").strip()
        kind_raw = str(body.get("source_kind") or "").strip().lower()
        if not source:
            raise DataSourceError("缺少 source")
        if not kind_raw:
            raise DataSourceError("缺少 source_kind（必须显式声明 live/replay/synthetic）")
        try:
            kind = SourceKind(kind_raw)
        except ValueError as exc:
            raise DataSourceError(f"未知 source_kind: {kind_raw}") from exc

        now = self.now_ms()
        payload = body.get("payload") or {}
        if not isinstance(payload, dict):
            raise DataSourceError("payload 必须是 JSON 对象")

        observed = body.get("observed_at_ms")
        if observed is not None and (not isinstance(observed, int) or observed < 0):
            raise DataSourceError("observed_at_ms 必须是非负整数")

        tq_raw = str(body.get("time_quality") or "unknown").lower()
        try:
            tq = TimeQuality(tq_raw)
        except ValueError as exc:
            raise DataSourceError(f"未知 time_quality: {tq_raw}") from exc

        obs = Observation(
            source=source,
            source_kind=kind,
            observed_at_ms=observed,
            received_at_ms=body.get("received_at_ms", now),
            time_quality=tq,
            payload=payload,
            unit=body.get("unit"),
            record_id=body.get("record_id"),
            request_id=body.get("request_id"),
            error=body.get("error"),
        )
        self.registry.ingest(obs)
        return obs_to_json(obs)

    def poll_device(self) -> list[dict[str, Any]]:
        """拉取设备最近观测并记一条网络可达性观测。设备不可达只记失败，不伪造数据。"""
        results: list[dict[str, Any]] = []
        now = self.now_ms()

        if not self.device_url:
            return results

        url = f"{self.device_url}/api/observation/last"
        try:
            with urllib.request.urlopen(url, timeout=5) as resp:  # noqa: S310 - 受控本地地址
                raw = resp.read().decode("utf-8", "replace")
            payload = json.loads(raw)
            obs = accel_observation_from_device(payload, now_ms=now)
            self.registry.ingest(obs)
            results.append(obs_to_json(obs))
            self.registry.ingest(
                network_reachability_observation(reachable=True, now_ms=now)
            )
        except (urllib.error.URLError, OSError, ValueError) as exc:
            reason = f"device_unreachable: {exc.__class__.__name__}"
            obs = network_reachability_observation(
                reachable=False, now_ms=now, detail=reason
            )
            self.registry.ingest(obs)
            results.append(obs_to_json(obs))
        return results

    # ---- 读取 ----

    def state(self) -> dict[str, Any]:
        now = self.now_ms()
        data = self.registry.describe_current_state(now)
        data["now_ms"] = now
        data["device_url_configured"] = bool(self.device_url)
        return data

    def sources(self) -> dict[str, Any]:
        now = self.now_ms()
        return {
            "now_ms": now,
            "sources": {
                name: state.to_dict()
                for name, state in self.registry.snapshot(now).items()
            },
        }

    def context(self) -> dict[str, Any]:
        """Week 11：三层上下文（原始观测 / 派生状态 / 交互决策）。"""
        from .context_assembly import ContextAssembler

        now = self.now_ms()
        assembly = ContextAssembler(self.registry).assemble(now)
        data = assembly.to_dict()
        data["explain"] = assembly.explain()
        return data

    def weeks(self) -> dict[str, Any]:
        """18 周总览：把全部周次的状态汇总到一个接口，供单一工作台展示。

        状态取自仓库真实记录（STATUS.md / 各周 STATE.md），不虚构。
        """
        rows = [
            (1, "传感数据采集与 Web 展示", "单元1", "DEV_COMPLETE", "PASS", "PASS", "MERGED", ""),
            (2, "实现 Web 远程采集指令与反馈", "单元1", "DEV_COMPLETE", "PASS", "PASS", "MERGED", ""),
            (3, "按键触发与物理反馈闭环", "单元1", "DEV_COMPLETE", "PASS", "PASS", "MERGED", ""),
            (4, "用自然语言查询与请求采集", "单元2", "DEV_COMPLETE", "PASS", "PASS", "MERGED", ""),
            (5, "接通按键说话与语音播报", "单元2", "DEV_COMPLETE", "PASS", "PARTIAL", "MERGED", "TTS 未实现"),
            (6, "让语音任务可以澄清与停止", "单元2", "DEV_COMPLETE", "PASS", "PARTIAL", "MERGED", "ASR 系统化验收缺"),
            (7, "按需获取一张环境图像", "单元3", "DEV_COMPLETE", "PASS", "PARTIAL", "MERGED", "failed 样例缺"),
            (8, "把视觉推理结果变成可理解反馈", "单元3", "DEV_COMPLETE", "PASS", "PARTIAL", "MERGED", "自启动待验"),
            (9, "用视觉事件触发一次主动询问", "单元3", "DEV_COMPLETE", "PASS", "NOT_VERIFIED", "PUSHED", ""),
            (10, "区分传感器观测与当前状态", "单元4", "DEV_COMPLETE", "PASS", "NOT_VERIFIED", "LOCAL_COMMITTED", ""),
            (11, "根据多源证据组织交互上下文", "单元4", "DEV_COMPLETE", "PASS", "NOT_VERIFIED", "LOCAL_COMMITTED", ""),
            (12, "让用户纠错影响后续提醒", "单元4", "DEV_COMPLETE", "PASS", "NOT_VERIFIED", "LOCAL_COMMITTED", ""),
            (13, "连接目标端推理与联网服务", "单元5", "DEV_COMPLETE", "PASS", "NOT_VERIFIED", "LOCAL_COMMITTED", ""),
            (14, "断网时明确告知，恢复后正确补传", "单元5", "DEV_COMPLETE", "PASS", "NOT_VERIFIED", "LOCAL_COMMITTED", ""),
            (15, "处理重复、迟到与过期任务", "单元5", "DEV_COMPLETE", "PASS", "NOT_VERIFIED", "LOCAL_COMMITTED", ""),
            (16, "用任务与运行数据检验体验", "单元6", "DEV_COMPLETE", "PASS", "NOT_VERIFIED", "LOCAL_COMMITTED", "两轮测试未执行"),
            (17, "完成改进与个人项目迁移", "单元6", "DEV_COMPLETE", "PASS", "NOT_VERIFIED", "LOCAL_COMMITTED", "迁移未执行"),
            (18, "现场验收与联合复盘", "单元6", "DEV_COMPLETE", "PASS", "NOT_VERIFIED", "LOCAL_COMMITTED", "未签署"),
        ]
        now = self.now_ms()
        live: dict[str, Any] = {
            "observations": self.registry.describe_current_state(now),
            "context_rule_version": None,
        }
        try:
            from .context_assembly import ContextAssembler

            live["context_rule_version"] = ContextAssembler(self.registry).assemble(now).rule_version
        except Exception:  # noqa: BLE001
            pass

        return {
            "total": len(rows),
            "course_version": "V2.1",
            "weeks": [
                {
                    "week": r[0],
                    "title": r[1],
                    "unit": r[2],
                    "dev": r[3],
                    "test": r[4],
                    "human": r[5],
                    "git": r[6],
                    "note": r[7],
                }
                for r in rows
            ],
            "live": live,
            "caveat": "自动测试为历史记录；人工验收多数未完成。结论 PARTIALLY_ACCEPTED。",
        }

    # ---- Week 12/14/15 可操作能力（供单一工作台调用） ----

    def prefs_state(self) -> dict[str, Any]:
        return self.hub.prefs_state()

    def prefs_action(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise DataSourceError("请求体必须是 JSON 对象")
        try:
            return self.hub.prefs_action(body, self.now_ms())
        except ValueError as exc:
            raise DataSourceError(str(exc)) from exc

    def prefs_rollback(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise DataSourceError("请求体必须是 JSON 对象")
        try:
            return self.hub.prefs_rollback(body)
        except ValueError as exc:
            raise DataSourceError(str(exc)) from exc

    def prefs_check(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise DataSourceError("请求体必须是 JSON 对象")
        try:
            return self.hub.prefs_check(body, self.now_ms())
        except ValueError as exc:
            raise DataSourceError(str(exc)) from exc

    def queue_state(self, online: bool = False) -> dict[str, Any]:
        return self.hub.queue_state(online=online)

    def queue_enqueue(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise DataSourceError("请求体必须是 JSON 对象")
        return self.hub.queue_enqueue(body, self.now_ms())

    def queue_flush(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            body = {}
        return self.hub.queue_flush(body, self.now_ms())

    def tasks_state(self) -> dict[str, Any]:
        return self.hub.tasks_state()

    def task_submit(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            body = {}
        return self.hub.task_submit(body, self.now_ms())

    def task_action(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise DataSourceError("请求体必须是 JSON 对象")
        try:
            return self.hub.task_action(body, self.now_ms())
        except ValueError as exc:
            raise DataSourceError(str(exc)) from exc

    def task_sweep(self) -> dict[str, Any]:
        return self.hub.task_sweep(self.now_ms())

    def capabilities(self) -> dict[str, Any]:
        """Week 13：能力表 + 在线时的可用情况。在线与否取自网络源的真实观测。"""
        from .capability_router import (
            Capability,
            CapabilityRouter,
            CapabilityStatus,
            RuntimeLocation,
        )

        now = self.now_ms()
        net = self.registry.state_of(SOURCE_NETWORK, now)
        online = net.status is AcquisitionStatus.SUCCESS

        router = CapabilityRouter(
            [
                Capability(
                    name="sensor_collect",
                    location=RuntimeLocation.DEVICE,
                    verified_on_device=True,
                    note="历史实机验收（W01–W03）；本会话未复验",
                ),
                Capability(
                    name="camera_capture",
                    location=RuntimeLocation.DEVICE,
                    verified_on_device=True,
                    note="历史实机验收（W07）；本会话未复验",
                ),
                Capability(
                    name="button_feedback",
                    location=RuntimeLocation.DEVICE,
                    verified_on_device=True,
                    note="历史实机验收（W03）；本会话未复验",
                ),
                Capability(
                    name="dbcnn_vision",
                    location=RuntimeLocation.NEAR_EDGE_PC,
                    status=CapabilityStatus.DEGRADED,
                    note="仅教学电脑 CPU 推理；阈值未标定；非设备端部署",
                ),
                Capability(
                    name="asr_whisper",
                    location=RuntimeLocation.NEAR_EDGE_PC,
                    note="教学电脑本地模型",
                ),
                Capability(
                    name="llm_nlu",
                    location=RuntimeLocation.CLOUD,
                    requires_network=True,
                    status=CapabilityStatus.UNAVAILABLE,
                    note="当前为确定性 nl_to_task 映射，未接入大模型",
                ),
            ]
        )
        out = router.available(online=online)
        out["summary"] = router.status_summary(online=online)
        out["location_table"] = router.location_table()
        return out


def obs_to_json(obs: Observation) -> dict[str, Any]:
    return {
        "source": obs.source,
        "source_kind": obs.source_kind.value,
        "observed_at_ms": obs.observed_at_ms,
        "received_at_ms": obs.received_at_ms,
        "time_quality": obs.time_quality.value,
        "payload": dict(obs.payload),
        "unit": obs.unit,
        "record_id": obs.record_id,
        "request_id": obs.request_id,
        "error": obs.error,
        "ok": obs.ok,
    }


# --------------------------------------------------------------------------- #
# HTTP 层
# --------------------------------------------------------------------------- #

INDEX_HTML = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>多源观测状态 · Week 10</title>
<style>
:root{color-scheme:dark}
body{margin:0;padding:16px;font:14px/1.6 system-ui,-apple-system,"Segoe UI",sans-serif;background:#12141a;color:#e6e8ee}
h1{font-size:18px;margin:0 0 4px}
.sub{color:#8b93a7;font-size:12px;margin-bottom:14px}
.grid{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(260px,1fr))}
.card{background:#1b1e27;border:1px solid #2a2f3c;border-radius:10px;padding:12px 14px}
.card h2{font-size:14px;margin:0 0 8px;display:flex;justify-content:space-between;align-items:center}
.badge{font-size:11px;padding:1px 7px;border-radius:99px;border:1px solid #3a4152;color:#aab2c5}
.kind-live{background:#12301f;border-color:#2a6b45;color:#6ee7a8}
.kind-replay{background:#2c2411;border-color:#6b5620;color:#f0c674}
.kind-synthetic{background:#2c1220;border-color:#6b2044;color:#f38bb8}
.st-success{color:#6ee7a8}.st-stale{color:#f0c674}.st-failed{color:#f38ba8}.st-not_attempted{color:#8b93a7}
.kv{display:grid;grid-template-columns:auto 1fr;gap:2px 10px;font-size:12.5px}
.kv dt{color:#8b93a7}.kv dd{margin:0;font-variant-numeric:tabular-nums}
.note{margin-top:12px;padding:10px 12px;border-radius:8px;background:#2a1f12;border:1px solid #6b5620;color:#f0c674;font-size:12.5px}
.ok{background:#12251a;border-color:#2a6b45;color:#6ee7a8}
footer{margin-top:14px;color:#69718a;font-size:11.5px}
</style></head><body>
<h1>多源观测状态</h1>
<div class="sub">Week 10 · 观测与当前状态分离 · 数据年龄按<b>观测时间</b>计算</div>
<div class="grid" id="grid"></div>
<div id="posnote"></div>
<footer id="foot"></footer>
<script>
const LABEL={accel:"惯性加速度",network:"网络可达性",location:"定位"};
const KIND_LABEL={live:"实时 live",replay:"回放 replay",synthetic:"合成 synthetic"};
const STATUS_LABEL={success:"成功",stale:"陈旧",failed:"失败",not_attempted:"未尝试"};

function ageText(ms){
  if(ms===null||ms===undefined) return "—";
  if(ms<1000) return ms+" ms";
  if(ms<60000) return (ms/1000).toFixed(1)+" s";
  if(ms<86400000) return Math.floor(ms/60000)+" min "+(Math.floor(ms%60000/1000))+" s";
  return Math.floor(ms/86400000)+" 天 "+(Math.floor(ms%86400000/3600000))+" h";
}
function fmt(ts){
  if(ts===null||ts===undefined) return "—";
  const d=new Date(ts); return isNaN(d)?"—":d.toLocaleTimeString("zh-CN",{hour12:false});
}
function card(name,s){
  const kind=s.source_kind?`<span class="badge kind-${s.source_kind}">${KIND_LABEL[s.source_kind]||s.source_kind}</span>`:'';
  const err=s.last_error?`<dt>最近错误</dt><dd style="color:#f38ba8">${s.last_error}</dd>`:'';
  return `<div class="card">
    <h2><span>${LABEL[name]||name} ${kind}</span>
      <span class="st-${s.status}">${STATUS_LABEL[s.status]||s.status}</span></h2>
    <dl class="kv">
      <dt>数据年龄</dt><dd>${ageText(s.data_age_ms)}</dd>
      <dt>观测时间</dt><dd>${s.observed_at_ms!=null?s.observed_at_ms+(s.time_quality==="device_relative"?" (设备相对)":""):"—"}</dd>
      <dt>接收时间</dt><dd>${fmt(s.received_at_ms)}</dd>
      <dt>时间质量</dt><dd>${s.time_quality||"—"}</dd>
      <dt>记录</dt><dd>${s.record_id||"—"}</dd>
      ${err}
    </dl></div>`;
}
async function tick(){
  try{
    const r=await fetch("/api/observations/state",{cache:"no-store"});
    const d=await r.json();
    document.getElementById("grid").innerHTML=
      Object.entries(d.sources).map(([n,s])=>card(n,s)).join("");
    const p=document.getElementById("posnote");
    p.className = d.position_available?"note ok":"note";
    p.textContent = d.position_available?"位置：有真实 live 定位源":"位置不可用："+(d.position_reason||"无真实定位源");
    document.getElementById("foot").textContent =
      "陈旧阈值 "+Math.round(d.stale_after_ms/1000)+" s · 刷新 "+new Date().toLocaleTimeString("zh-CN",{hour12:false})
      + " · 设备采集 "+(d.device_url_configured?"已配置":"未配置");
  }catch(e){
    document.getElementById("foot").textContent="状态获取失败："+e.message;
  }
}
tick(); setInterval(tick,3000);
</script></body></html>
"""


class ObservationsHandler(BaseHTTPRequestHandler):
    server_version = "ObservationsServer/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        logging.info("%s - %s", self.address_string(), fmt % args)

    # ---- 基础 ----

    def _common_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")

    def _apply_cors(self) -> None:
        origin = allowed_origin(self.headers.get("Origin"))
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Max-Age", "600")
        if (self.headers.get("Access-Control-Request-Private-Network") or "").lower() == "true":
            if origin:
                self.send_header("Access-Control-Allow-Private-Network", "true")

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.close_connection = True
        self._common_headers()
        self._apply_cors()
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, status: int, html: str) -> None:
        body = html.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.close_connection = True
        self._common_headers()
        self._apply_cors()
        self.end_headers()
        self.wfile.write(body)

    @property
    def service(self) -> ObservationsService:
        return self.server.service  # type: ignore[attr-defined]

    _MAX_BODY = 256 * 1024
    _DRAIN_LIMIT = 2 * 1024 * 1024

    def _drain_body(self) -> None:
        """读取并缓存请求体；超限时只关闭连接，不再等待客户端发送。"""
        if getattr(self, "_body_read", False):
            return
        self._body_read = True
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            self._body = b""
            return
        if length > self._MAX_BODY:
            # 超限也要把请求体读掉再响应：半开连接会让 Windows 客户端收到 RST。
            # 只在硬上限内丢弃，超过则只能断开。
            self._body = b""
            self._body_too_large = True
            remaining = min(length, self._DRAIN_LIMIT)
            while remaining > 0:
                chunk = self.rfile.read(min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
            if length > self._DRAIN_LIMIT:
                self.close_connection = True
            return
        self._body = self.rfile.read(length)

    def _read_json(self) -> Any:
        self._drain_body()
        if getattr(self, "_body_too_large", False):
            raise DataSourceError("请求体过大")
        body = getattr(self, "_body", b"")
        if not body:
            raise DataSourceError("请求体为空")
        return json.loads(body.decode("utf-8"))

    # ---- 路由 ----

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        self._common_headers()
        self._apply_cors()
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/":
            self._send_html(200, INDEX_HTML)
            return
        if path == "/health":
            self._send_json(
                200,
                {
                    "status": "ok",
                    "device_url_configured": bool(self.service.device_url),
                    "stale_after_ms": self.service.registry.stale_after_ms,
                    "sources": list(self.service.registry.snapshot(self.service.now_ms())),
                },
            )
            return
        if path == "/api/observations/state":
            self._send_json(200, self.service.state())
            return
        if path == "/api/observations/sources":
            self._send_json(200, self.service.sources())
            return
        if path == "/api/context":
            self._send_json(200, self.service.context())
            return
        if path == "/api/capabilities":
            self._send_json(200, self.service.capabilities())
            return
        if path == "/api/weeks":
            self._send_json(200, self.service.weeks())
            return
        if path == "/api/prefs":
            self._send_json(200, self.service.prefs_state())
            return
        if path == "/api/queue":
            online = "online=true" in (self.path.split("?", 1) + [""])[1]
            self._send_json(200, self.service.queue_state(online=online))
            return
        if path == "/api/tasks":
            self._send_json(200, self.service.tasks_state())
            return
        self._send_json(404, {"error": "not_found", "path": path})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        # 先读完请求体再响应：未读体就关闭连接会让客户端收到 RST
        # （Windows 上表现为 ConnectionAbortedError），这里统一先排空。
        self._drain_body()

        if path in (
            "/api/prefs/action",
            "/api/prefs/rollback",
            "/api/prefs/check",
            "/api/queue/enqueue",
            "/api/queue/flush",
            "/api/tasks/submit",
            "/api/tasks/action",
            "/api/tasks/sweep",
        ):
            try:
                body = self._read_json() if path != "/api/tasks/sweep" else {}
            except DataSourceError as exc:
                self._send_json(400, {"error": "invalid_request", "detail": str(exc)})
                return
            except json.JSONDecodeError as exc:
                self._send_json(400, {"error": "invalid_json", "detail": str(exc)})
                return
            try:
                if path == "/api/prefs/action":
                    out = self.service.prefs_action(body)
                elif path == "/api/prefs/rollback":
                    out = self.service.prefs_rollback(body)
                elif path == "/api/prefs/check":
                    out = self.service.prefs_check(body)
                elif path == "/api/queue/enqueue":
                    out = self.service.queue_enqueue(body)
                elif path == "/api/queue/flush":
                    out = self.service.queue_flush(body)
                elif path == "/api/tasks/submit":
                    out = self.service.task_submit(body)
                elif path == "/api/tasks/action":
                    out = self.service.task_action(body)
                else:
                    out = self.service.task_sweep()
            except DataSourceError as exc:
                self._send_json(400, {"error": "invalid_operation", "detail": str(exc)})
                return
            self._send_json(200, out)
            return
        if path == "/api/observations/ingest":
            try:
                body = self._read_json()
                result = self.service.ingest_payload(body)
            except DataSourceError as exc:
                self._send_json(400, {"error": "invalid_observation", "detail": str(exc)})
                return
            except json.JSONDecodeError as exc:
                self._send_json(400, {"error": "invalid_json", "detail": str(exc)})
                return
            self._send_json(201, result)
            return
        self._send_json(404, {"error": "not_found", "path": path})


class ObservationsServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr: tuple[str, int], service: ObservationsService) -> None:
        super().__init__(addr, ObservationsHandler)
        self.service = service


def create_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    service: Optional[ObservationsService] = None,
) -> ObservationsServer:
    if not _is_loopback_host(host):
        raise ValueError("只允许绑定回环地址（127.0.0.1 / ::1 / localhost）")
    return ObservationsServer((host, port), service or ObservationsService())


def _start_poller(service: ObservationsService, interval: float) -> Optional[threading.Thread]:
    if not service.device_url or interval <= 0:
        return None

    stop = threading.Event()

    def loop() -> None:
        while not stop.is_set():
            try:
                service.poll_device()
            except Exception:  # noqa: BLE001 - 轮询不得终止服务
                logging.exception("device poll failed")
            stop.wait(interval)

    t = threading.Thread(target=loop, name="observations-device-poller", daemon=True)
    t.start()
    return t


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Week 10 多源观测状态服务")
    parser.add_argument("--host", default=os.environ.get("OBS_HOST", DEFAULT_HOST))
    parser.add_argument("--port", type=int, default=int(os.environ.get("OBS_PORT", DEFAULT_PORT)))
    parser.add_argument("--device-url", default=os.environ.get("OBS_DEVICE_URL", DEFAULT_DEVICE_URL))
    parser.add_argument("--poll-seconds", type=float, default=DEFAULT_POLL_SECONDS)
    parser.add_argument("--stale-after-ms", type=int, default=DEFAULT_STALE_AFTER_MS)
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    service = ObservationsService(
        device_url=args.device_url, stale_after_ms=args.stale_after_ms
    )
    if not _is_loopback_host(args.host):
        print("拒绝：只允许绑定回环地址")
        return 2

    _start_poller(service, args.poll_seconds)
    server = create_server(args.host, args.port, service)
    logging.info("多源观测服务 %s:%s (device=%s)", args.host, args.port, args.device_url or "未配置")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
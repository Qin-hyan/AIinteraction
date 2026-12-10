"""PC worker for the course VPS hub.

Two jobs, both initiated by this process (the VPS can never call the PC):

1. **report**  — push local results to the VPS:
     * device/PC status snapshot   -> POST api/device/status
     * DBCNN vision records        -> POST api/vision/records
     * ASR/task results            -> POST api/voice/tasks
     * multi-source / 18-week / hub snapshots -> POST api/meta/<key>

2. **execute** — poll ``GET api/commands/pending`` and run queued commands
   locally (camera capture, vision analysis, voice recording, preferences,
   outbox, task ledger, help events), then post the result back.

Credentials come from a file OUTSIDE the repository, pointed to by the
``VPS_SECRET_FILE`` environment variable. Nothing is written to disk here.

Run:
    set VPS_SECRET_FILE=<path outside repo>
    python -m service.vps_reporter
"""

from __future__ import annotations

import base64
import json
import os
import time
import urllib.error
import urllib.request

VPS_HOST = os.environ.get("VPS_HOST", "123.58.43.162")
VPS_USER = os.environ.get("VPS_USER", "qinhongyan")
VPS_BASE = f"http://{VPS_HOST}/groups/{VPS_USER}"
SECRET_FILE = os.environ.get("VPS_SECRET_FILE", "")

PC_OBS = os.environ.get("PC_OBS_URL", "http://127.0.0.1:8095")
PC_VISION = os.environ.get("PC_VISION_URL", "http://127.0.0.1:8090")
PC_VOICE = os.environ.get("PC_VOICE_URL", "http://127.0.0.1:8080")
DEVICE_URL = os.environ.get("DEVICE_URL", "").rstrip("/")

REPORT_INTERVAL = int(os.environ.get("REPORT_INTERVAL", "10"))
COMMAND_INTERVAL = int(os.environ.get("COMMAND_INTERVAL", "3"))

_MAX_SEEN = 2000


def _load_password() -> str:
    if not SECRET_FILE:
        raise RuntimeError("VPS_SECRET_FILE 未设置（应指向仓库外的密码文件）")
    with open(SECRET_FILE, "r", encoding="utf-8-sig") as fh:
        value = fh.read().strip()
    if not value:
        raise RuntimeError("密码文件为空")
    return value


def _auth_header(password: str) -> str:
    return "Basic " + base64.b64encode(f"{VPS_USER}:{password}".encode()).decode()


def _request(method: str, url: str, password: str, payload=None, timeout: int = 15):
    data = None
    headers = {"Authorization": _auth_header(password)}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw.decode("utf-8")) if raw else {})
    except urllib.error.HTTPError as exc:
        return exc.code, {"error": exc.reason}
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        # 网络抖动（超时/断线）不能让执行端退出
        return 0, {"error": f"net: {type(exc).__name__}"}


def vps_get(path: str, password: str):
    return _request("GET", VPS_BASE + path, password)


def vps_post(path: str, password: str, payload):
    return _request("POST", VPS_BASE + path, password, payload)


def local_get(url: str):
    with urllib.request.urlopen(url, timeout=8) as resp:
        return json.loads(resp.read().decode("utf-8"))


def local_post(url: str, payload=None):
    data = json.dumps(payload or {}).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=90) as resp:
        raw = resp.read()
        return json.loads(raw.decode("utf-8")) if raw else {}


def device_get(path: str):
    if not DEVICE_URL:
        raise RuntimeError("DEVICE_URL 未配置")
    with urllib.request.urlopen(DEVICE_URL + path, timeout=8) as resp:
        return json.loads(resp.read().decode("utf-8"))


def device_post(path: str):
    if not DEVICE_URL:
        raise RuntimeError("DEVICE_URL 未配置")
    req = urllib.request.Request(DEVICE_URL + path, data=b"", method="POST")
    with urllib.request.urlopen(req, timeout=15) as resp:
        raw = resp.read()
        return json.loads(raw.decode("utf-8")) if raw else {}


# ---------------------------------------------------------------- command handlers


def _cmd_camera_capture(_args):
    return device_post("/api/camera/capture")


def _cmd_vision_analyze_latest(_args):
    if not DEVICE_URL:
        raise RuntimeError("DEVICE_URL 未配置")
    gallery = device_get("/api/camera/gallery")
    photos = gallery.get("photos") or []
    if not photos:
        raise RuntimeError("设备上没有照片，请先采集")
    index = photos[0].get("index", 0)
    with urllib.request.urlopen(f"{DEVICE_URL}/api/camera/photo?index={index}", timeout=15) as resp:
        image = resp.read()
    req = urllib.request.Request(PC_VISION + "/api/vision/analyze", data=image, method="POST",
                                 headers={"Content-Type": "image/jpeg"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        rec = json.loads(resp.read().decode("utf-8"))
    analysis = rec.get("analysis") or {}
    return {
        "record_id": rec.get("record_id"),
        "score": analysis.get("score"),
        "decision": analysis.get("decision"),
        "rule": (analysis.get("rule_diagnostics") or {}).get("label"),
        "source": (rec.get("input") or {}).get("source"),
    }


def _cmd_voice_start(_args):
    return local_post(PC_VOICE + "/api/voice/start")


def _cmd_voice_stop(_args):
    return local_post(PC_VOICE + "/api/voice/stop")


def _cmd_prefs_action(args):
    return local_post(PC_OBS + "/api/prefs/action",
                      {"action": args.get("action"), "source": args.get("source", "vision"),
                       "reason": args.get("reason", "low_detail")})


def _cmd_queue_enqueue(args):
    return local_post(PC_OBS + "/api/queue/enqueue", {"count": args.get("count", 2)})


def _cmd_queue_flush(args):
    return local_post(PC_OBS + "/api/queue/flush", {"online": bool(args.get("online"))})


def _cmd_tasks_submit(_args):
    return local_post(PC_OBS + "/api/tasks/submit", {})


def _tasks_action(action):
    def run(args):
        request_id = args.get("request_id")
        if not request_id:
            raise RuntimeError("缺少 request_id（先点“新建任务”）")
        return local_post(PC_OBS + "/api/tasks/action",
                          {"request_id": request_id, "action": action})
    return run


def _cmd_tasks_sweep(_args):
    return local_post(PC_OBS + "/api/tasks/sweep", {})


def _cmd_help(action):
    def run(_args):
        return device_post(f"/api/help/{action}")
    return run


COMMANDS = {
    "camera.capture": _cmd_camera_capture,
    "vision.analyze_latest": _cmd_vision_analyze_latest,
    "voice.start": _cmd_voice_start,
    "voice.stop": _cmd_voice_stop,
    "prefs.action": _cmd_prefs_action,
    "queue.enqueue": _cmd_queue_enqueue,
    "queue.flush": _cmd_queue_flush,
    "tasks.submit": _cmd_tasks_submit,
    "tasks.cancel": _tasks_action("cancel"),
    "tasks.timeout": _tasks_action("timeout"),
    "tasks.complete": _tasks_action("complete"),
    "tasks.sweep": _cmd_tasks_sweep,
    "help.confirm": _cmd_help("confirm"),
    "help.cancel": _cmd_help("cancel"),
}

# 只允许本地执行的命令；页面无法注入任意动作
assert all(k in COMMANDS for k in (
    "camera.capture", "vision.analyze_latest", "voice.start", "voice.stop"))


# ---------------------------------------------------------------- reporting


class Reporter:
    def __init__(self, password: str):
        self.password = password
        self.seen_vision: set[str] = set()
        self.seen_voice: set[str] = set()
        self.last_hub_upload = 0.0
        self.last_meta_upload = 0.0

    # ---- helpers ----
    def _try(self, fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except Exception as exc:  # noqa: BLE001 - 单个来源失败不能中断整体
            print(f"[skip] {fn.__name__}: {type(exc).__name__}: {exc}", flush=True)
            return None

    # ---- device / pc status ----
    def report_status(self):
        payload = {"role": "pc-worker", "ts": time.time()}
        sensor = self._try(device_get, "/api/sensor")
        if sensor:
            payload.update({
                "device_id": sensor.get("device_id"),
                "accel_x": sensor.get("accel_x"),
                "accel_y": sensor.get("accel_y"),
                "accel_z": sensor.get("accel_z"),
                "button": sensor.get("button"),
                "uptime_ms": sensor.get("uptime_ms"),
            })
        help_status = self._try(device_get, "/api/help/status")
        if help_status:
            payload["help"] = help_status
        cam = self._try(device_get, "/api/camera/status")
        if cam:
            payload["camera"] = {"cap_task_status": cam.get("cap_task_status"),
                                 "total": cam.get("total"), "retained": cam.get("retained")}
        sensor_or_help = sensor or help_status
        if sensor_or_help:
            device_id = payload.get("device_id") or "esp32s3-eye-wk01"
            # 设备自身已直报 accel/uptime；这里补充「电脑才能读到」的 help/camera，
            # 用独立 device_id 避免与设备自身状态行互相覆盖。
            aux = {"help": payload.get("help"), "camera": payload.get("camera"),
                   "device_id": device_id, "ts": time.time(),
                   # 设备自身心跳只发电量/运行信息，这里补上可读的实时数据
                   "accel_x": payload.get("accel_x"),
                   "accel_y": payload.get("accel_y"),
                   "accel_z": payload.get("accel_z"),
                   "button": payload.get("button"),
                   "uptime_ms": payload.get("uptime_ms")}
            vps_post("/api/device/status", self.password,
                     {"device_id": device_id + "-help", "payload": aux})
        vps_post("/api/device/status", self.password,
                 {"device_id": "pc-worker", "payload": {"role": "pc-worker", "ts": time.time()}})

    # ---- vision ----
    def report_vision(self):
        data = self._try(local_get, PC_VISION + "/api/vision/records?limit=20")
        if not data:
            return
        for rec in (data.get("records") or []):
            rid = rec.get("record_id")
            if not rid or rid in self.seen_vision:
                continue
            analysis = rec.get("analysis") or {}
            rules = analysis.get("rule_diagnostics") or {}
            vps_post("/api/vision/records", self.password, {
                "record_id": rid,
                "score": analysis.get("score"),
                "decision": analysis.get("decision"),
                "rule": rules.get("label"),
                "source": (rec.get("input") or {}).get("source"),
                "created_at": time.time(),
            })
            self.seen_vision.add(rid)
        if len(self.seen_vision) > _MAX_SEEN:
            self.seen_vision = set(list(self.seen_vision)[-_MAX_SEEN:])

    # ---- voice ----
    def report_voice(self):
        status = self._try(local_get, PC_VOICE + "/api/voice/status")
        if not status:
            return
        task = status.get("task") or {}
        rid = task.get("request_id")
        if not rid or rid in self.seen_voice:
            return
        result = task.get("result") or {}
        vps_post("/api/voice/tasks", self.password, {
            "request_id": rid,
            "state": task.get("state"),
            "asr_text": (status.get("asr") or {}).get("text"),
            "intent": result.get("intent"),
            "message": result.get("message"),
            "created_at": time.time(),
        })
        self.seen_voice.add(rid)
        if len(self.seen_voice) > _MAX_SEEN:
            self.seen_voice = set(list(self.seen_voice)[-_MAX_SEEN:])

    # ---- meta snapshots (multi-source / 18 weeks / hub) ----
    def report_meta(self):
        now = time.time()
        if now - self.last_meta_upload >= 30:
            state = self._try(local_get, PC_OBS + "/api/observations/state")
            if state:
                ctx = self._try(local_get, PC_OBS + "/api/context")
                state["rule_version"] = (ctx or {}).get("rule_version")
                vps_post("/api/meta/multi", self.password, {"value": state})
            weeks = self._try(local_get, PC_OBS + "/api/weeks")
            if weeks:
                vps_post("/api/meta/weeks", self.password, {"value": weeks})
            self.last_meta_upload = now

        if now - self.last_hub_upload >= 20:
            prefs = self._try(local_get, PC_OBS + "/api/prefs")
            queue = self._try(local_get, PC_OBS + "/api/queue")
            tasks = self._try(local_get, PC_OBS + "/api/tasks")
            snap = {}
            if prefs:
                snap["prefs"] = f"版本 {prefs.get('version')} · " + \
                    json.dumps(prefs.get("prefs") or {}, ensure_ascii=False)[:200]
            if queue:
                counts = queue.get("counts") or {}
                snap["queue"] = (queue.get("user_status") or {}).get("message") or \
                    f"本地 {counts.get('local_saved')} / 待发 {counts.get('pending_send')} / 已接收 {counts.get('received')} / 丢弃 {counts.get('dropped_recorded')}"
            if tasks:
                summary = tasks.get("summary") or {}
                snap["tasks"] = f"任务总数 {summary.get('total')} · 状态 {json.dumps(summary.get('by_state') or {}, ensure_ascii=False)}"
            if snap:
                vps_post("/api/meta/hub", self.password, {"value": snap})
            self.last_hub_upload = now

    # ---- command loop ----
    def execute_pending(self):
        code, data = vps_get("/api/commands/pending", self.password)
        if code != 200:
            return
        for cmd in (data.get("commands") or []):
            cmd_id = cmd.get("cmd_id")
            kind = cmd.get("kind")
            try:
                args = json.loads(cmd.get("args") or "{}")
            except Exception:
                args = {}
            handler = COMMANDS.get(kind)
            if handler is None:
                vps_post(f"/api/commands/{cmd_id}/result", self.password,
                         {"ok": False, "result": {"error": f"unsupported command: {kind}"}})
                print(f"[cmd] {kind} unsupported", flush=True)
                continue
            print(f"[cmd] {kind} {args}", flush=True)
            try:
                result = handler(args) or {}
                vps_post(f"/api/commands/{cmd_id}/result", self.password,
                         {"ok": True, "result": result})
            except Exception as exc:  # noqa: BLE001
                vps_post(f"/api/commands/{cmd_id}/result", self.password,
                         {"ok": False, "result": {"error": f"{type(exc).__name__}: {exc}"}})
                print(f"[cmd] {kind} failed: {exc}", flush=True)


def main() -> int:
    password = _load_password()
    reporter = Reporter(password)
    print(f"vps reporter -> {VPS_BASE} (device={DEVICE_URL or '未配置'})", flush=True)
    last_report = 0.0
    while True:
        try:
            reporter.execute_pending()
        except Exception as exc:  # noqa: BLE001
            print(f"[poll] {type(exc).__name__}: {exc}", flush=True)
        now = time.time()
        if now - last_report >= REPORT_INTERVAL:
            # 每个来源单独护航：单个失败（含 VPS 超时）不影响其它来源，也不退出进程
            for name, fn in (
                ("status", reporter.report_status),
                ("vision", reporter.report_vision),
                ("voice", reporter.report_voice),
                ("meta", reporter.report_meta),
            ):
                try:
                    fn()
                except Exception as exc:  # noqa: BLE001
                    print(f"[report:{name}] {type(exc).__name__}: {exc}", flush=True)
            last_report = now
        time.sleep(COMMAND_INTERVAL)


if __name__ == "__main__":
    raise SystemExit(main())
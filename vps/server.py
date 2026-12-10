"""Course VPS backend — the single hub for the whole course console.

Architecture (why it looks like this)
-------------------------------------
The platform gives each group 384 MiB / 0.25 CPU, forbids ``pip install`` and
blocks outbound network access. Speech recognition and DBCNN inference therefore
cannot run here. Instead the VPS acts as a **hub**:

    device ──HTTP──▶ VPS  (storage + the single web console)
    PC worker ─────▶ VPS  (uploads vision/voice results)
    browser ───────▶ VPS  (reads everything; sends commands)
    PC worker ◀───── VPS  (polls commands, executes them locally, posts back)

The browser therefore only ever talks to this one origin. Nothing in the page
depends on 127.0.0.1, so the console works from any device on any network.

Storage layout (all under /data):
  observations   device sensor uploads
  vision_records DBCNN analysis results pushed by the PC worker
  voice_tasks    ASR / task results pushed by the PC worker
  device_status  latest state snapshot per device
  meta           small key/value snapshots (week overview, capabilities …)
  commands       command queue consumed by the PC worker
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:  # package import (pytest)
    from .console import CONSOLE_HTML
except ImportError:  # script execution on the platform (python server.py)
    from console import CONSOLE_HTML  # type: ignore[no-redef]

APP_VERSION = "vps-hub-v3"
PORT = int(os.environ.get("PORT", "8000"))
MAX_BODY = 64 * 1024
MAX_LIST = 200


def _resolve_data_dir() -> str:
    for candidate in (
        os.environ.get("DATA_DIR"),
        "/data",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"),
    ):
        if not candidate:
            continue
        try:
            os.makedirs(candidate, exist_ok=True)
            probe = os.path.join(candidate, ".write_probe")
            with open(probe, "w", encoding="utf-8") as fh:
                fh.write("ok")
            os.remove(probe)
            return candidate
        except OSError:
            continue
    raise RuntimeError("no writable data directory")


DATA_DIR = _resolve_data_dir()
DB_PATH = os.path.join(DATA_DIR, "app.db")
_DB_LOCK = threading.Lock()
_STARTED_AT = time.time()

SCHEMA = """
CREATE TABLE IF NOT EXISTS observations (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id    TEXT NOT NULL,
    source       TEXT NOT NULL,
    record_id    TEXT,
    request_id   TEXT,
    observed_ms  INTEGER,
    received_ms  INTEGER,
    time_quality TEXT,
    payload      TEXT NOT NULL,
    created_at   REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_obs_device ON observations(device_id, id DESC);

CREATE TABLE IF NOT EXISTS requests (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id  TEXT NOT NULL UNIQUE,
    device_id   TEXT NOT NULL,
    action      TEXT NOT NULL,
    status      TEXT NOT NULL,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL,
    note        TEXT
);

CREATE TABLE IF NOT EXISTS vision_records (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    record_id   TEXT NOT NULL UNIQUE,
    score       REAL,
    decision    TEXT,
    rule        TEXT,
    source      TEXT,
    created_at  REAL NOT NULL,
    payload     TEXT
);

CREATE TABLE IF NOT EXISTS voice_tasks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id  TEXT NOT NULL UNIQUE,
    state       TEXT,
    asr_text    TEXT,
    intent      TEXT,
    message     TEXT,
    created_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS device_status (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id   TEXT NOT NULL,
    payload     TEXT NOT NULL,
    created_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_status_device ON device_status(device_id, id DESC);

CREATE TABLE IF NOT EXISTS meta (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS commands (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    cmd_id      TEXT NOT NULL UNIQUE,
    kind        TEXT NOT NULL,
    args        TEXT,
    status      TEXT NOT NULL,
    result      TEXT,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cmd_status ON commands(status, id DESC);
"""


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db() -> None:
    with _DB_LOCK, _connect() as conn:
        conn.executescript(SCHEMA)


def _now() -> float:
    return time.time()


def _now_ms() -> int:
    return int(time.time() * 1000)


def _json_bytes(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _clamp_limit(raw, default=50):
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return default
    return max(1, min(n, MAX_LIST))


class Handler(BaseHTTPRequestHandler):
    server_version = APP_VERSION
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        return

    # ---------------- plumbing ----------------
    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.close_connection = True
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, obj) -> None:
        self._send(status, _json_bytes(obj), "application/json; charset=utf-8")

    def _err(self, status: int, code: str, message: str) -> None:
        self._json(status, {"ok": False, "error": code, "message": message})

    def _body(self):
        raw_len = self.headers.get("Content-Length")
        try:
            length = int(raw_len or "0")
        except ValueError:
            raise ValueError("Content-Length 非法")
        if length <= 0:
            raise ValueError("请求体为空")
        if length > MAX_BODY:
            raise ValueError("请求体过大")
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"不是合法 JSON: {exc}") from exc

    # ---------------- GET ----------------
    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        path, query = parsed.path, urllib.parse.parse_qs(parsed.query)
        try:
            if path in ("/", "/index.html"):
                self._send(200, CONSOLE_HTML.encode("utf-8"), "text/html; charset=utf-8")
                return
            if path == "/api/health":
                self._health()
                return
            if path == "/api/observations":
                self._observations(query)
                return
            if path == "/api/observations/latest":
                self._latest_observation(query)
                return
            if path == "/api/devices":
                self._devices()
                return
            if path == "/api/vision/records":
                self._vision_records(query)
                return
            if path == "/api/voice/tasks":
                self._voice_tasks(query)
                return
            if path == "/api/device/status":
                self._device_status_get(query)
                return
            if path.startswith("/api/meta/"):
                self._meta_get(path.rsplit("/", 1)[-1])
                return
            if path == "/api/commands":
                self._commands_list(query)
                return
            if path == "/api/commands/pending":
                self._commands_pending()
                return
            if path.startswith("/api/commands/"):
                self._command_get(path.rsplit("/", 1)[-1])
                return
            if path.startswith("/api/requests/"):
                self._request_status(path.rsplit("/", 1)[-1])
                return
            self._err(404, "not_found", f"未知路径 {path}")
        except ValueError as exc:
            self._err(400, "invalid_request", str(exc))
        except Exception as exc:  # noqa: BLE001
            self._err(500, "internal_error", f"{type(exc).__name__}: {exc}")

    def _health(self):
        with _DB_LOCK, _connect() as conn:
            def count(table):
                return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

            self._json(200, {
                "ok": True,
                "version": APP_VERSION,
                "data_dir": DATA_DIR,
                "db": os.path.basename(DB_PATH),
                "observations_total": count("observations"),
                "vision_total": count("vision_records"),
                "voice_total": count("voice_tasks"),
                "devices_total": conn.execute(
                    "SELECT COUNT(DISTINCT device_id) FROM observations").fetchone()[0],
                "pending_commands": conn.execute(
                    "SELECT COUNT(*) FROM commands WHERE status='submitted'").fetchone()[0],
                "uptime_seconds": round(time.time() - _STARTED_AT, 1),
            })

    def _observations(self, query):
        limit = _clamp_limit((query.get("limit") or ["50"])[0])
        device_id = (query.get("device_id") or [None])[0]
        with _DB_LOCK, _connect() as conn:
            if device_id:
                rows = conn.execute(
                    "SELECT * FROM observations WHERE device_id=? ORDER BY id DESC LIMIT ?",
                    (device_id, limit)).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM observations ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        self._json(200, {"ok": True, "count": len(rows),
                         "observations": [dict(r) for r in rows]})

    def _latest_observation(self, query):
        device_id = (query.get("device_id") or [None])[0]
        with _DB_LOCK, _connect() as conn:
            if device_id:
                row = conn.execute(
                    "SELECT * FROM observations WHERE device_id=? ORDER BY id DESC LIMIT 1",
                    (device_id,)).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM observations ORDER BY id DESC LIMIT 1").fetchone()
        if row is None:
            self._err(404, "no_data", "尚无观测")
            return
        self._json(200, {"ok": True, "observation": dict(row)})

    def _devices(self):
        with _DB_LOCK, _connect() as conn:
            rows = conn.execute(
                """SELECT device_id, COUNT(*) AS n, MAX(received_ms) AS last_received
                   FROM observations GROUP BY device_id ORDER BY MAX(id) DESC""").fetchall()
        self._json(200, {"ok": True, "devices": [
            {"device_id": r["device_id"], "observations": r["n"],
             "last_received_ms": r["last_received"]} for r in rows]})

    def _vision_records(self, query):
        limit = _clamp_limit((query.get("limit") or ["20"])[0])
        with _DB_LOCK, _connect() as conn:
            rows = conn.execute(
                "SELECT * FROM vision_records ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        self._json(200, {"ok": True, "count": len(rows),
                         "records": [dict(r) for r in rows]})

    def _voice_tasks(self, query):
        limit = _clamp_limit((query.get("limit") or ["20"])[0])
        with _DB_LOCK, _connect() as conn:
            rows = conn.execute(
                "SELECT * FROM voice_tasks ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        self._json(200, {"ok": True, "count": len(rows), "tasks": [dict(r) for r in rows]})

    def _device_status_get(self, query):
        device_id = (query.get("device_id") or [None])[0]
        with _DB_LOCK, _connect() as conn:
            if device_id:
                rows = conn.execute(
                    "SELECT * FROM device_status WHERE device_id=? ORDER BY id DESC LIMIT 1",
                    (device_id,)).fetchall()
            else:
                rows = conn.execute(
                    """SELECT s.* FROM device_status s
                       JOIN (SELECT device_id, MAX(id) AS mx FROM device_status GROUP BY device_id) t
                         ON s.id = t.mx ORDER BY s.id DESC""").fetchall()
        self._json(200, {"ok": True, "status": [dict(r) for r in rows]})

    def _meta_get(self, key):
        with _DB_LOCK, _connect() as conn:
            row = conn.execute("SELECT * FROM meta WHERE key=?", (key,)).fetchone()
        if row is None:
            self._err(404, "not_found", f"没有 {key}")
            return
        try:
            value = json.loads(row["value"])
        except Exception:
            value = row["value"]
        self._json(200, {"ok": True, "key": key, "value": value,
                         "updated_at": row["updated_at"]})

    def _commands_list(self, query):
        limit = _clamp_limit((query.get("limit") or ["20"])[0])
        with _DB_LOCK, _connect() as conn:
            rows = conn.execute(
                "SELECT * FROM commands ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        self._json(200, {"ok": True, "commands": [dict(r) for r in rows]})

    def _commands_pending(self):
        with _DB_LOCK, _connect() as conn:
            rows = conn.execute(
                "SELECT * FROM commands WHERE status='submitted' ORDER BY id ASC LIMIT 20").fetchall()
        self._json(200, {"ok": True, "commands": [dict(r) for r in rows]})

    def _command_get(self, cmd_id):
        with _DB_LOCK, _connect() as conn:
            row = conn.execute("SELECT * FROM commands WHERE cmd_id=?", (cmd_id,)).fetchone()
        if row is None:
            self._err(404, "not_found", "指令不存在")
            return
        self._json(200, {"ok": True, "command": dict(row)})

    def _request_status(self, request_id):
        with _DB_LOCK, _connect() as conn:
            row = conn.execute("SELECT * FROM requests WHERE request_id=?", (request_id,)).fetchone()
        if row is None:
            self._err(404, "not_found", "请求号不存在")
            return
        self._json(200, {"ok": True, "request": dict(row)})

    # ---------------- POST ----------------
    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        try:
            if path == "/api/observations":
                self._ingest_observation()
                return
            if path == "/api/vision/records":
                self._ingest_vision()
                return
            if path == "/api/voice/tasks":
                self._ingest_voice()
                return
            if path == "/api/device/status":
                self._ingest_status()
                return
            if path.startswith("/api/meta/"):
                self._meta_put(path.rsplit("/", 1)[-1])
                return
            if path == "/api/commands":
                self._command_create()
                return
            if path.startswith("/api/commands/") and path.endswith("/result"):
                cmd_id = path[len("/api/commands/"):-len("/result")]
                self._command_result(cmd_id)
                return
            if path == "/api/requests":
                self._create_request()
                return
            self._err(404, "not_found", f"未知路径 {path}")
        except ValueError as exc:
            self._err(400, "invalid_request", str(exc))
        except Exception as exc:  # noqa: BLE001
            self._err(500, "internal_error", f"{type(exc).__name__}: {exc}")

    def _ingest_observation(self):
        body = self._body()
        if not isinstance(body, dict):
            raise ValueError("请求体必须是 JSON 对象")
        device_id = str(body.get("device_id") or "").strip()
        source = str(body.get("source") or "").strip()
        if not device_id or len(device_id) > 64:
            raise ValueError("device_id 必填且不超过 64 字符")
        if not source or len(source) > 32:
            raise ValueError("source 必填且不超过 32 字符")
        payload = body.get("payload", body.get("data", {}))
        if not isinstance(payload, (dict, list)):
            raise ValueError("payload 必须是对象或数组")
        observed = body.get("observed_ms")
        if observed is not None and not isinstance(observed, int):
            raise ValueError("observed_ms 必须是整数")
        received = _now_ms()
        request_id = body.get("request_id")
        with _DB_LOCK, _connect() as conn:
            cur = conn.execute(
                """INSERT INTO observations
                   (device_id, source, record_id, request_id, observed_ms, received_ms,
                    time_quality, payload, created_at) VALUES (?,?,?,?,?,?,?,?,?)""",
                (device_id, source,
                 str(body["record_id"]) if body.get("record_id") else None,
                 str(request_id) if request_id else None,
                 observed, received, str(body.get("time_quality") or "unknown")[:24],
                 json.dumps(payload, ensure_ascii=False)[:8000], _now()))
            new_id = cur.lastrowid
            if request_id:
                conn.execute(
                    "UPDATE requests SET status='completed', updated_at=? "
                    "WHERE request_id=? AND status<>'completed'", (_now(), str(request_id)))
        self._json(201, {"ok": True, "id": new_id, "received_ms": received})

    def _ingest_vision(self):
        body = self._body()
        if not isinstance(body, dict):
            raise ValueError("请求体必须是 JSON 对象")
        record_id = str(body.get("record_id") or "").strip()
        if not record_id or len(record_id) > 80:
            raise ValueError("record_id 必填且不超过 80 字符")
        with _DB_LOCK, _connect() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO vision_records
                   (record_id, score, decision, rule, source, created_at, payload)
                   VALUES (?,?,?,?,?,?,?)""",
                (record_id, body.get("score"), str(body.get("decision") or "")[:32],
                 str(body.get("rule") or "")[:48], str(body.get("source") or "")[:32],
                 float(body.get("created_at") or _now()),
                 json.dumps(body, ensure_ascii=False)[:8000]))
        self._json(201, {"ok": True, "record_id": record_id})

    def _ingest_voice(self):
        body = self._body()
        if not isinstance(body, dict):
            raise ValueError("请求体必须是 JSON 对象")
        request_id = str(body.get("request_id") or "").strip()
        if not request_id or len(request_id) > 80:
            raise ValueError("request_id 必填且不超过 80 字符")
        with _DB_LOCK, _connect() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO voice_tasks
                   (request_id, state, asr_text, intent, message, created_at)
                   VALUES (?,?,?,?,?,?)""",
                (request_id, str(body.get("state") or "")[:24],
                 str(body.get("asr_text") or "")[:400],
                 str(body.get("intent") or "")[:48],
                 str(body.get("message") or "")[:4000], float(body.get("created_at") or _now())))
        self._json(201, {"ok": True, "request_id": request_id})

    def _ingest_status(self):
        body = self._body()
        if not isinstance(body, dict):
            raise ValueError("请求体必须是 JSON 对象")
        device_id = str(body.get("device_id") or "").strip()
        if not device_id or len(device_id) > 64:
            raise ValueError("device_id 必填")
        payload = body.get("payload", {})
        if not isinstance(payload, (dict, list)):
            raise ValueError("payload 必须是对象或数组")
        with _DB_LOCK, _connect() as conn:
            conn.execute(
                "INSERT INTO device_status (device_id, payload, created_at) VALUES (?,?,?)",
                (device_id, json.dumps(payload, ensure_ascii=False)[:8000], _now()))
            conn.execute(
                "DELETE FROM device_status WHERE device_id=? AND id NOT IN "
                "(SELECT id FROM device_status WHERE device_id=? ORDER BY id DESC LIMIT 200)",
                (device_id, device_id))
        self._json(201, {"ok": True, "device_id": device_id})

    def _meta_put(self, key):
        if not key or len(key) > 48:
            raise ValueError("meta key 非法")
        body = self._body()
        value = body.get("value") if isinstance(body, dict) else body
        with _DB_LOCK, _connect() as conn:
            conn.execute(
                "INSERT INTO meta (key, value, updated_at) VALUES (?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key, json.dumps(value, ensure_ascii=False)[:16000], _now()))
        self._json(201, {"ok": True, "key": key})

    def _command_create(self):
        body = self._body()
        if not isinstance(body, dict):
            raise ValueError("请求体必须是 JSON 对象")
        kind = str(body.get("kind") or "").strip()
        if not kind or len(kind) > 48:
            raise ValueError("kind 必填")
        cmd_id = str(body.get("cmd_id") or f"cmd-{_now_ms()}")
        ts = _now()
        with _DB_LOCK, _connect() as conn:
            cur = conn.execute(
                "SELECT id FROM commands WHERE cmd_id=?", (cmd_id,)).fetchone()
            if cur:
                raise ValueError("cmd_id 已存在")
            conn.execute(
                "INSERT INTO commands (cmd_id, kind, args, status, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?)",
                (cmd_id, kind, json.dumps(body.get("args") or {}, ensure_ascii=False)[:4000],
                 "submitted", ts, ts))
        self._json(201, {"ok": True, "cmd_id": cmd_id, "status": "submitted"})

    def _command_result(self, cmd_id):
        body = self._body()
        if not isinstance(body, dict):
            raise ValueError("请求体必须是 JSON 对象")
        status = "done" if body.get("ok", True) else "failed"
        with _DB_LOCK, _connect() as conn:
            row = conn.execute("SELECT id FROM commands WHERE cmd_id=?", (cmd_id,)).fetchone()
            if row is None:
                raise ValueError("指令不存在")
            conn.execute(
                "UPDATE commands SET status=?, result=?, updated_at=? WHERE cmd_id=?",
                (status, json.dumps(body.get("result") or {}, ensure_ascii=False)[:8000],
                 _now(), cmd_id))
        self._json(200, {"ok": True, "cmd_id": cmd_id, "status": status})

    def _create_request(self):
        body = self._body()
        if not isinstance(body, dict):
            raise ValueError("请求体必须是 JSON 对象")
        device_id = str(body.get("device_id") or "").strip()
        if not device_id:
            raise ValueError("device_id 必填")
        request_id = str(body.get("request_id") or f"req-{_now_ms()}")
        ts = _now()
        with _DB_LOCK, _connect() as conn:
            try:
                conn.execute(
                    "INSERT INTO requests (request_id, device_id, action, status, created_at, updated_at)"
                    " VALUES (?,?,?,?,?,?)",
                    (request_id, device_id, str(body.get("action") or "collect_once")[:32],
                     "submitted", ts, ts))
            except sqlite3.IntegrityError:
                raise ValueError("request_id 已存在")
        self._json(201, {"ok": True, "request_id": request_id, "status": "submitted"})


def main() -> None:
    init_db()
    httpd = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    httpd.daemon_threads = True
    print(f"{APP_VERSION} listening on 0.0.0.0:{PORT} data_dir={DATA_DIR}", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
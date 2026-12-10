"""Course VPS backend for the AI-interaction prototype (stdlib only).

Why stdlib only: the platform does NOT run pip install, and third-party wheels
must be vendored for Linux/Python 3.12. A pure-stdlib service keeps the upload
small (the whole group filesystem is 256 MiB) and removes ABI risk.

Responsibilities (course week 01/02):
  * receive observations uploaded by the ESP32 (or by the PC bridge)
  * persist them under /data (sqlite3)
  * expose query endpoints + a small HTML page
  * keep a request/ack scaffold for remote "collect once" commands

Deployment facts from the platform guide:
  * must listen on 0.0.0.0:$PORT (platform sets PORT=8000)
  * persistent data lives in /data
  * the gateway strips the "/groups/<account>/" prefix before forwarding,
    so the app always sees "/" and "/api/..."
  * HTML must use RELATIVE urls ("api/..."), never absolute "/api/..." as
    that would point at the server root instead of the group prefix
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

APP_VERSION = "vps-observatory-v2"
PORT = int(os.environ.get("PORT", "8000"))
MAX_BODY = 64 * 1024
MAX_LIST = 200


def _resolve_data_dir() -> str:
    """/data in the container; fall back to ./data for local testing."""
    for candidate in (os.environ.get("DATA_DIR"), "/data", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")):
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


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db() -> None:
    with _DB_LOCK, _connect() as conn:
        conn.executescript(
            """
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
            """
        )


def _now_ms() -> int:
    return int(time.time() * 1000)


def _json_bytes(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")





class Handler(BaseHTTPRequestHandler):
    server_version = APP_VERSION
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # keep the platform runtime log tidy
        return

    # ---------- helpers ----------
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

    def _read_json(self):
        raw = self.headers.get("Content-Length")
        try:
            length = int(raw or "0")
        except ValueError:
            raise ValueError("Content-Length 非法")
        if length <= 0:
            raise ValueError("请求体为空")
        if length > MAX_BODY:
            raise ValueError("请求体过大")
        data = self.rfile.read(length)
        try:
            return json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"不是合法 JSON: {exc}") from exc

    # ---------- GET ----------
    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        try:
            if path in ("/", "/index.html"):
                self._send(200, CONSOLE_HTML.encode("utf-8"), "text/html; charset=utf-8")
                return
            if path == "/api/health":
                self._health()
                return
            if path == "/api/observations/latest":
                self._latest(query)
                return
            if path == "/api/observations":
                self._list(query)
                return
            if path == "/api/devices":
                self._devices()
                return
            if path.startswith("/api/requests/"):
                self._request_status(path.rsplit("/", 1)[-1])
                return
            self._err(404, "not_found", f"未知路径 {path}")
        except Exception as exc:  # noqa: BLE001
            self._err(500, "internal_error", f"{type(exc).__name__}: {exc}")

    def _health(self):
        with _DB_LOCK, _connect() as conn:
            total = conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
            devices = conn.execute("SELECT COUNT(DISTINCT device_id) FROM observations").fetchone()[0]
        self._json(200, {
            "ok": True,
            "version": APP_VERSION,
            "data_dir": DATA_DIR,
            "db": os.path.basename(DB_PATH),
            "observations_total": total,
            "devices_total": devices,
            "uptime_seconds": round(time.time() - _STARTED_AT, 1),
        })

    def _latest(self, query):
        device_id = (query.get("device_id") or [None])[0]
        with _DB_LOCK, _connect() as conn:
            if device_id:
                row = conn.execute(
                    "SELECT * FROM observations WHERE device_id=? ORDER BY id DESC LIMIT 1",
                    (device_id,)).fetchone()
            else:
                row = conn.execute("SELECT * FROM observations ORDER BY id DESC LIMIT 1").fetchone()
        if row is None:
            self._json(404, {"ok": False, "error": "no_data", "message": "尚无观测"})
            return
        self._json(200, {"ok": True, "observation": self._row(row)})

    def _list(self, query):
        try:
            limit = int((query.get("limit") or ["50"])[0])
        except ValueError:
            self._err(400, "invalid_limit", "limit 必须是整数")
            return
        limit = max(1, min(limit, MAX_LIST))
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
                         "observations": [self._row(r) for r in rows]})

    def _devices(self):
        with _DB_LOCK, _connect() as conn:
            rows = conn.execute(
                """SELECT device_id, COUNT(*) AS n, MAX(id) AS last_id, MAX(received_ms) AS last_received
                   FROM observations GROUP BY device_id ORDER BY last_id DESC""").fetchall()
        self._json(200, {"ok": True, "devices": [
            {"device_id": r["device_id"], "observations": r["n"],
             "last_received_ms": r["last_received"]} for r in rows]})

    def _request_status(self, request_id):
        with _DB_LOCK, _connect() as conn:
            row = conn.execute("SELECT * FROM requests WHERE request_id=?", (request_id,)).fetchone()
        if row is None:
            self._err(404, "not_found", "请求号不存在")
            return
        self._json(200, {"ok": True, "request": dict(row)})

    @staticmethod
    def _row(row):
        return {
            "id": row["id"],
            "device_id": row["device_id"],
            "source": row["source"],
            "record_id": row["record_id"],
            "request_id": row["request_id"],
            "observed_ms": row["observed_ms"],
            "received_ms": row["received_ms"],
            "time_quality": row["time_quality"],
            "payload": row["payload"],
        }

    # ---------- POST ----------
    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        try:
            if path == "/api/observations":
                self._ingest()
                return
            if path == "/api/requests":
                self._create_request()
                return
            self._err(404, "not_found", f"未知路径 {path}")
        except ValueError as exc:
            self._err(400, "invalid_request", str(exc))
        except Exception as exc:  # noqa: BLE001
            self._err(500, "internal_error", f"{type(exc).__name__}: {exc}")

    def _ingest(self):
        body = self._read_json()
        if not isinstance(body, dict):
            raise ValueError("请求体必须是 JSON 对象")
        device_id = str(body.get("device_id") or "").strip()
        source = str(body.get("source") or "").strip()
        if not device_id or len(device_id) > 64:
            raise ValueError("device_id 必填且不超过 64 字符")
        if not source or len(source) > 32:
            raise ValueError("source 必填且不超过 32 字符")
        record_id = body.get("record_id")
        if record_id is not None and len(str(record_id)) > 64:
            raise ValueError("record_id 过长")
        payload = body.get("payload") if "payload" in body else body.get("data")
        if payload is None:
            payload = {}
        if not isinstance(payload, (dict, list)):
            raise ValueError("payload 必须是对象或数组")
        payload_text = json.dumps(payload, ensure_ascii=False)[:8000]
        observed_ms = body.get("observed_ms")
        if observed_ms is not None and not isinstance(observed_ms, int):
            raise ValueError("observed_ms 必须是整数")
        time_quality = str(body.get("time_quality") or "unknown")[:24]
        request_id = body.get("request_id")
        received = _now_ms()

        with _DB_LOCK, _connect() as conn:
            cur = conn.execute(
                """INSERT INTO observations
                   (device_id, source, record_id, request_id, observed_ms, received_ms, time_quality, payload, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (device_id, source, str(record_id) if record_id else None,
                 str(request_id) if request_id else None, observed_ms, received,
                 time_quality, payload_text, time.time()))
            new_id = cur.lastrowid
            if request_id:
                conn.execute(
                    "UPDATE requests SET status='completed', updated_at=? WHERE request_id=? AND status<>'completed'",
                    (time.time(), str(request_id)))
        self._json(201, {"ok": True, "id": new_id, "received_ms": received})

    def _create_request(self):
        body = self._read_json()
        if not isinstance(body, dict):
            raise ValueError("请求体必须是 JSON 对象")
        device_id = str(body.get("device_id") or "").strip()
        if not device_id:
            raise ValueError("device_id 必填")
        action = str(body.get("action") or "collect_once")[:32]
        request_id = str(body.get("request_id") or f"req-{_now_ms()}")
        if len(request_id) > 64:
            raise ValueError("request_id 过长")
        ts = time.time()
        with _DB_LOCK, _connect() as conn:
            try:
                conn.execute(
                    "INSERT INTO requests (request_id, device_id, action, status, created_at, updated_at, note) VALUES (?,?,?,?,?,?,?)",
                    (request_id, device_id, action, "submitted", ts, ts, None))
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
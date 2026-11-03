"""Auditable local MES receiver for APS front-end integration rehearsal.

This process is deliberately separate from APS.  It accepts only the dispatch
contract used by ``/integration/mes/push``, keeps an in-memory idempotent batch
store, and writes every request/response to a local NDJSON audit file.
It is a test stand-in, not a production MES implementation.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


HOST = os.getenv("LOCAL_MES_HOST", "127.0.0.1")
PORT = int(os.getenv("LOCAL_MES_PORT", "9443"))
AUDIT = Path(__file__).with_name("local_mes_mock.ndjson")
BATCHES: dict[str, dict] = {}


def audit(event: dict) -> None:
    event = {"time": datetime.now(timezone.utc).isoformat(), **event}
    with AUDIT.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(event, ensure_ascii=False) + "\n")


class Handler(BaseHTTPRequestHandler):
    server_version = "BozhongLocalMES/1.0"

    def log_message(self, *_args):
        return

    def send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json(self) -> dict:
        size = int(self.headers.get("Content-Length", "0"))
        return json.loads(self.rfile.read(size) or b"{}")

    def do_GET(self) -> None:
        if self.path == "/health":
            self.send_json(200, {"status": "ok", "service": "local-mes-receiver"})
            return
        if self.path.startswith("/api/v1/dispatch/status"):
            # APS uses this only after a timeout.  Return the previously accepted
            # batch, preserving the same external idempotency boundary.
            from urllib.parse import parse_qs, urlparse

            batch_id = parse_qs(urlparse(self.path).query).get("batchId", [""])[0]
            result = BATCHES.get(batch_id, {"batchId": batch_id, "items": []})
            audit({"direction": "IN", "method": "GET", "path": self.path, "response": result})
            self.send_json(200, result)
            return
        self.send_json(404, {"error": "endpoint_not_defined"})

    def do_POST(self) -> None:
        if self.path != "/api/v1/dispatch":
            self.send_json(404, {"error": "endpoint_not_defined"})
            return
        payload = self.read_json()
        batch_id = str(payload.get("batchId") or "")
        tasks = payload.get("tasks") or []
        if not batch_id or not isinstance(tasks, list):
            self.send_json(422, {"error": "batchId_and_tasks_required"})
            return
        if batch_id in BATCHES:
            result = BATCHES[batch_id]
            audit({"direction": "IN", "method": "POST", "path": self.path, "duplicate": True, "request": payload, "response": result})
            self.send_json(200, {**result, "duplicate": True})
            return
        items = [
            {
                "taskId": str(task.get("taskId")),
                "status": "success",
                "externalTaskId": f"MES-{task.get('taskId')}",
            }
            for task in tasks
        ]
        result = {"batchId": batch_id, "status": "success", "total": len(items), "success": len(items), "failed": 0, "items": items}
        BATCHES[batch_id] = result
        audit({"direction": "IN", "method": "POST", "path": self.path, "duplicate": False, "request": payload, "response": result})
        self.send_json(200, result)


if __name__ == "__main__":
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"local MES receiver listening on http://{HOST}:{PORT}", flush=True)
    server.serve_forever()

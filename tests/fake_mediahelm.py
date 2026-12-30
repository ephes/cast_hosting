"""A stand-in for Mediahelm behind real HTTP. It follows the rules of its jobs that matter here."""

import hashlib
import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

from PIL import Image

KEY = "group.0b7f3c1e-5d2a-4c68-9e41-7a1d2f6b8c90.key-that-no-customer-may-see"
FILM = b"converted film"


class FakeMediahelm:
    def __init__(self) -> None:
        self.jobs: dict[str, dict] = {}
        self.results: dict[str, list[bytes]] = {}
        self.requests: list[str] = []
        self.finished = 0
        self.down = False
        self.full = False
        self.workers = True
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: object) -> None:
                pass

            def answer(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                fake.requests.append(f"{self.command} {self.path}")
                if fake.down:
                    status, data = 502, b"Bad Gateway"
                elif self.headers["Authorization"] != f"Bearer {KEY}":
                    status, data = 401, json.dumps({"error": {"code": "unauthorized", "retry": False}}).encode()
                else:
                    status, data = fake.handle(self.command, self.path, body)
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_DELETE = answer

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def handle(self, method: str, path: str, body: bytes) -> tuple[int, bytes]:
        if method == "POST":
            wanted = json.loads(body)
            job = next((job for job in self.jobs.values() if job["key"] == wanted["key"]), None)
            if job is None:
                if self.full:
                    return 507, json.dumps({"error": {"code": "storage_full", "retry": True}}).encode()
                job = {"id": str(uuid4()), "state": "waiting", "received": 0, "outputs": [], "error": None, **wanted}
                self.jobs[job["id"]] = job
            return 200, json.dumps(job).encode()
        number, _, rest = path.removeprefix("/v1/jobs/").partition("/")
        job = self.jobs.get(number)
        if job is None:
            return 404, json.dumps({"error": {"code": "not_found", "retry": False}}).encode()
        if method == "DELETE":
            del self.jobs[number]
            return 204, b""
        if rest.startswith("outputs/"):
            return 200, self.results[number][int(rest.removeprefix("outputs/"))]
        if method == "PUT":
            job["received"], job["state"] = len(body), "queued"
            self.results[number] = [FILM] if job["kind"] == "video" else self.scale(body, job["renditions"])
        elif job["state"] == "queued" and self.workers:
            job["state"] = "succeeded"
            job["outputs"] = [self.describe(result) for result in self.results[number]]
            self.finished += 1
        return 200, json.dumps(job).encode()

    @staticmethod
    def scale(original: bytes, renditions: list[dict]) -> list[bytes]:
        results = []
        for wanted in renditions:
            result = io.BytesIO()
            Image.open(io.BytesIO(original)).convert("RGB").resize((4, 4)).save(result, wanted["format"])
            results.append(result.getvalue())
        return results

    @staticmethod
    def describe(result: bytes) -> dict:
        about = {"size": len(result), "sha256": hashlib.sha256(result).hexdigest()}
        return {**about, "width": 4, "height": 4, "duration": 1.5}

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

"""A stand-in for Voxhelm behind real HTTP. It follows the rules of its uploads and jobs that matter here."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

KEY = "key-that-no-customer-may-see"
TEXTS = [
    (0, 700, "SPEAKER_00", "Willkommen beim Testfunk."),
    (700, 1000, "SPEAKER_01", "Danke & hallo."),
]


def clock(ms: int, separator: str) -> str:
    return f"00:00:{ms // 1000:02}{separator}{ms % 1000:03}"


ARTIFACTS = {
    "podlove": {
        "transcripts": [
            {"start": clock(a, "."), "start_ms": a, "end": clock(b, "."), "end_ms": b, "speaker": who, "voice": who}
            | {"text": text}
            for a, b, who, text in TEXTS
        ]
    },
    "dote": {
        "lines": [
            {"startTime": clock(a, ","), "endTime": clock(b, ","), "speakerDesignation": who, "text": text}
            for a, b, who, text in TEXTS
        ]
    },
    # Voxhelm names no speakers here.
    "vtt": "WEBVTT\n\n"
    + "\n\n".join(f"{clock(a, '.')} --> {clock(b, '.')}\n{text.replace('&', '&amp;')}" for a, b, _, text in TEXTS)
    + "\n",
}


class FakeVoxhelm:
    def __init__(self, port: int = 0) -> None:
        self.uploads: dict[str, int] = {}
        self.jobs: list[dict] = []
        self.requests: list[str] = []
        self.down = 0  # an HTTP status, as the proxy answers for a computer that is off
        self.hang = 0.0  # seconds before each answer
        self.lose = ""  # path whose answers get lost after the work is done
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: object) -> None:
                pass

            def do_GET(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                fake.requests.append(f"{self.command} {self.path}")
                time.sleep(fake.hang)
                status, answer = fake.answer(self.path, self.headers, body)
                if fake.lose == self.path:
                    self.close_connection = True
                    return
                data = (answer if isinstance(answer, str) else json.dumps(answer)).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_POST = do_GET

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def answer(self, path: str, headers, body: bytes) -> tuple[int, object]:
        if self.down:
            return self.down, "Bad Gateway"
        if path == "/v1/health":
            return 200, {"status": "ok"}
        if headers["Authorization"] != f"Bearer {KEY}":
            return self.refuse(401, "Invalid bearer token.")
        kind, _, name = path.removeprefix("/v1/").partition("/")
        match kind, name:
            case "uploads", "":
                size = len(body.split(b"\r\n\r\n", 1)[1].rsplit(b"\r\n--", 1)[0])
                upload = str(uuid4())
                self.uploads[upload] = size
                return 201, {"id": upload, "size_bytes": size}
            case "jobs", "":
                return self.submit(json.loads(body))
            case "jobs", _:
                job = next((job for job in self.jobs if job["id"] == name), None)
                return (200, self.public(job)) if job else self.refuse(404, "Job not found.")
            case "artifacts", _:
                return 200, ARTIFACTS[name]
        return self.refuse(404, "Not found.")

    @staticmethod
    def refuse(status: int, message: str) -> tuple[int, object]:
        return status, {"error": {"message": message}}

    def submit(self, payload: dict) -> tuple[int, object]:
        # Priority and context are no part of a job's identity.
        identity = {key: value for key, value in payload.items() if key not in {"priority", "context"}}
        for job in reversed(self.jobs):
            if job["identity"] == identity and job["state"] != "failed":
                return 200, self.public(job)
        if payload["input"]["kind"] != "upload" or payload["input"]["upload_id"] not in self.uploads:
            return self.refuse(400, "Unknown input.upload_id.")
        job = {"id": str(uuid4()), "state": "queued", "payload": payload, "identity": identity}
        self.jobs.append(job)
        return 201, self.public(job)

    @staticmethod
    def public(job: dict) -> dict:
        answer = {"id": job["id"], "state": job["state"]}
        if job["state"] == "succeeded":
            answer["result"] = {"artifacts": {name: f"/v1/artifacts/{name}" for name in ARTIFACTS}}
        if job["state"] == "failed":
            answer["error"] = {"message": "Remote worker reported a terminal failure."}
        return answer

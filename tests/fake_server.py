"""What the fake networks share: a local HTTP server that keeps what it was sent, and can fail."""

import json
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Self
from urllib.parse import parse_qs, urlsplit


@dataclass
class Request:
    method: str
    path: str
    query: dict[str, str]
    headers: dict[str, str]
    body: bytes

    @property
    def json(self) -> Any:
        return json.loads(self.body)

    @property
    def form(self) -> dict[str, str]:
        return {key: values[0] for key, values in parse_qs(self.body.decode()).items()}


# An answer the next matching request gets instead of the real one: a status and a JSON body,
# "drop" (the connection dies with the request unread by the network) or
# "lose" (it dies after the network took it).
Fault = tuple[int, Any] | str


@dataclass
class FakeServer:
    requests: list[Request] = field(default_factory=list)
    faults: list[tuple[str, Fault]] = field(default_factory=list)  # "METHOD /path-part", answer

    def __enter__(self) -> Self:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _handle(self) -> None:
                url = urlsplit(self.path)
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                query = {key: values[0] for key, values in parse_qs(url.query).items()}
                headers = {key.lower(): value for key, value in self.headers.items()}
                request = Request(self.command, url.path, query, headers, body)
                fake.requests.append(request)
                fault = fake.take_fault(request)
                if fault == "drop":
                    self.close_connection = True
                    return
                status, answer, extra = (
                    (fault[0], fault[1], {}) if isinstance(fault, tuple) else fake.answer(request)
                )
                if fault == "lose":
                    self.close_connection = True
                    return
                payload = json.dumps(answer).encode() if answer is not None else b""
                self.send_response(status)
                for name, value in extra.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = do_PUT = _handle

            def log_message(self, format: str, *args: object) -> None: ...

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True).start()
        return self

    def __exit__(self, *_: object) -> None:
        self._server.shutdown()
        self._server.server_close()

    def take_fault(self, request: Request) -> Fault | None:
        for index, (match, fault) in enumerate(self.faults):
            method, part = match.split(" ")
            if request.method == method and part in request.path:
                del self.faults[index]
                return fault
        return None

    def sent(self, match: str) -> list[Request]:
        method, part = match.split(" ")
        return [r for r in self.requests if r.method == method and part in r.path]

    def answer(self, request: Request) -> tuple[int, Any, dict[str, str]]:
        """The status, the JSON body and more headers."""
        raise NotImplementedError


class MemoryTokens:
    def __init__(self, **tokens: str) -> None:
        self.tokens = {f"youtube:{name}": token for name, token in tokens.items()}

    def get(self, account: str) -> str | None:
        return self.tokens.get(account)

    def set(self, account: str, token: str) -> None:
        self.tokens[account] = token


class FakeClock:
    def __init__(self) -> None:
        self.waits_seconds: list[float] = []
        self.time = datetime(2026, 12, 29, 12, tzinfo=UTC)

    def now(self) -> datetime:
        return self.time

    def sleep(self, seconds: float) -> None:
        self.waits_seconds.append(seconds)
        self.time += timedelta(seconds=seconds)

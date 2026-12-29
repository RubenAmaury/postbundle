"""The browser half of a login: the OAuth authorization code flow for an app on this machine.

A listener on 127.0.0.1 receives the answer (RFC 8252), checked by `state`; PKCE (RFC 7636) makes
the code worthless to anyone else.
"""

import base64
import hashlib
import queue
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler
from socketserver import ThreadingTCPServer
from urllib.parse import parse_qs, urlencode, urlsplit

from postbundle.ports import PublishError

TIMEOUT_SECONDS = 300


@dataclass(frozen=True)
class Grant:
    """What the token endpoint needs to give the tokens."""

    code: str
    code_verifier: str
    redirect_uri: str


class _Listener(ThreadingTCPServer):  # threads: browsers open spare connections and leave them idle
    daemon_threads = True


def ask_permission_by_address(
    auth_url: str, params: dict[str, str], log_in: Callable[[str], str]
) -> str:
    """The same for a network that sends a login only to an https address, where no listener here
    can be: `log_in` opens the login and returns the address the browser ended at, which the
    creator copies. Returns the code; the app's secret is what makes it worthless to others."""
    state = secrets.token_urlsafe(32)
    query = params | {"response_type": "code", "state": state}
    try:
        answer = parse_qs(urlsplit(log_in(f"{auth_url}?{urlencode(query)}").strip()).query)
    except ValueError:
        answer = {}
    if not secrets.compare_digest(answer.get("state", [""])[0].encode(), state.encode()):
        raise PublishError("that is not the address this login ended at: run it again")
    if "code" not in answer:
        raise PublishError(f"the login was refused: {answer.get('error', ['no reason given'])[0]}")
    return answer["code"][0]


def ask_permission(
    auth_url: str,
    params: dict[str, str],
    open_browser: Callable[[str], object],
    timeout_seconds: float = TIMEOUT_SECONDS,
    *,
    callback_path: str = "",
    hex_challenge: bool = False,
) -> Grant:
    """`callback_path`, and `hex_challenge` instead of base64url, are for a network that asks."""
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    answers: queue.Queue[dict[str, list[str]]] = queue.Queue()

    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def do_GET(self) -> None:
            url = urlsplit(self.path)
            answer = parse_qs(url.query)
            sent_state = answer.get("state", [""])[0]
            # Any page can call this port, so an answer without our state is ignored.
            ours = (
                url.path == (callback_path or "/")
                and secrets.compare_digest(sent_state.encode(), state.encode())
                and ("code" in answer or "error" in answer)
            )
            page = b"Done. Close this tab and go back to the terminal." if ours else b"Not found."
            self.send_response(200 if ours else 404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)
            if ours:
                answers.put(answer)

        def log_message(self, format: str, *args: object) -> None:
            """The default prints the request line, which holds the code."""

    with _Listener(("127.0.0.1", 0), Handler) as listener:
        redirect_uri = f"http://127.0.0.1:{listener.server_address[1]}{callback_path}"
        digest = hashlib.sha256(verifier.encode())
        base64_challenge = base64.urlsafe_b64encode(digest.digest()).rstrip(b"=").decode()
        query = params | {
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "state": state,
            "code_challenge": digest.hexdigest() if hex_challenge else base64_challenge,
            "code_challenge_method": "S256",
        }
        threading.Thread(target=listener.serve_forever, daemon=True).start()
        try:
            open_browser(f"{auth_url}?{urlencode(query)}")
            answer = answers.get(timeout=timeout_seconds)
        except queue.Empty:
            raise PublishError("nobody finished the login in the browser: run it again") from None
        finally:
            listener.shutdown()
    if "code" not in answer:
        raise PublishError(f"the login was refused: {answer['error'][0]}")
    return Grant(answer["code"][0], verifier, redirect_uri)

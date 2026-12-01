"""HTTP server for the ChatKit dashboard (OpenMind Research Console).

Standard-library only: serves the static console in ``chatkit/`` and a
small JSON API backed by :mod:`omjb.chatkit`. Every API route except
``/api/health`` requires a ``Authorization: Bearer <token>`` header;
permissions are enforced server-side in :class:`omjb.chatkit.ChatKitService`
— the frontend never decides what an actor may do.

API
---
``GET  /api/health``                       — public liveness probe.
``GET  /api/chatkit/me``                  — actor + role for the token.
``GET  /api/chatkit/metrics``             — metric counts (any role).
``GET  /api/chatkit/report?mode=<mode>``  — concise | formal | explanatory.
``GET  /api/chatkit/records``             — redacted evidence records.
``GET  /api/chatkit/reviews``             — manual reviews (any role).
``POST /api/chatkit/reviews``             — propose a review (reviewer+).
``POST /api/chatkit/reviews/<id>/authorize`` — authorize (approver only,
  never the proposer).
``GET  /api/chatkit/audit``               — audit trail (reviewer+).

Run it::

    CHATKIT_TOKENS='{"tok-1": {"actor": "alice", "role": "reviewer"}, ...}'
    python -m omjb.chatkit_server --report chatkit/fixtures/sample-report.json

The server refuses to start without at least one token: there is no
anonymous mode and no default credential.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .chatkit import (
    AuthError,
    ChatKitAuth,
    ChatKitService,
    PermissionDenied,
    load_tokens_from_env,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = REPO_ROOT / "chatkit"

_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
}


def _bearer_token(handler):
    header = handler.headers.get("Authorization", "")
    if header.startswith("Bearer "):
        return header[7:].strip()
    return None


class ChatKitHandler(BaseHTTPRequestHandler):
    service = None  # set by create_server
    static_dir = STATIC_DIR

    # Silence default request logging (tokens must never appear in logs).
    def log_message(self, *args):
        pass

    def _send_json(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_static(self, path):
        target = (self.static_dir / path.lstrip("/")).resolve()
        if not str(target).startswith(str(self.static_dir.resolve())):
            self._send_json(404, {"error": "not found"})
            return
        if target.is_dir():
            target = target / "index.html"
        if not target.exists():
            self._send_json(404, {"error": "not found"})
            return
        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type",
                         _CONTENT_TYPES.get(target.suffix,
                                            "application/octet-stream"))
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read_json_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except ValueError as exc:
            raise ValueError(f"request body is not valid JSON: {exc}") from exc

        if not isinstance(body, dict):
            raise ValueError("request body must be a JSON object")
        return body

    def _handle_api(self, method, parsed):
        path = parsed.path
        token = _bearer_token(self)
        try:
            if path == "/api/health" and method == "GET":
                return 200, {"status": "ok", "service": "chatkit"}
            if path == "/api/chatkit/me" and method == "GET":
                return 200, self.service.get_me(token)
            if path == "/api/chatkit/metrics" and method == "GET":
                return 200, self.service.get_metrics(token)
            if path == "/api/chatkit/report" and method == "GET":
                mode = parse_qs(parsed.query).get("mode", ["concise"])[0]
                return 200, self.service.get_report(token, mode)
            if path == "/api/chatkit/records" and method == "GET":
                return 200, {"records": self.service.list_records(token)}
            if path == "/api/chatkit/reviews" and method == "GET":
                return 200, {"reviews": self.service.list_reviews(token)}
            if path == "/api/chatkit/reviews" and method == "POST":
                body = self._read_json_body()
                review = self.service.propose_review(
                    token, body.get("probe_id"), body.get("decision"),
                    body.get("notes", ""))
                return 201, review
            if (path.startswith("/api/chatkit/reviews/")
                    and path.endswith("/authorize") and method == "POST"):
                try:
                    review_id = int(path.split("/")[4])
                except (IndexError, ValueError):
                    return 400, {"error": "invalid review id"}
                body = self._read_json_body()
                review = self.service.authorize_review(
                    token, review_id, body.get("approve"))
                return 200, review
            if path == "/api/chatkit/audit" and method == "GET":
                return 200, {"audit": self.service.get_audit(token)}
        except AuthError as exc:
            return 401, {"error": str(exc)}
        except PermissionDenied as exc:
            return 403, {"error": str(exc)}
        except ValueError as exc:
            return 400, {"error": str(exc)}
        return 404, {"error": "not found"}

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/"):
            status, payload = self._handle_api("GET", parsed)
            self._send_json(status, payload)
            return
        if parsed.path in ("/", "/index.html"):
            self._send_static("index.html")
            return
        self._send_static(parsed.path)

    def do_POST(self):
        parsed = urlparse(self.path)
        if not parsed.path.startswith("/api/"):
            self._send_json(404, {"error": "not found"})
            return
        status, payload = self._handle_api("POST", parsed)
        self._send_json(status, payload)


def create_server(report_path, tokens, review_path, host="127.0.0.1",
                  port=0, static_dir=None):
    """Build a ChatKit server. ``tokens`` is the token -> actor map."""
    if not tokens:
        raise ValueError("no ChatKit tokens configured: set CHATKIT_TOKENS")
    auth = ChatKitAuth(tokens)
    service = ChatKitService(report_path, auth, review_path)
    handler = type("BoundChatKitHandler", (ChatKitHandler,), {})
    handler.service = service
    if static_dir is not None:
        handler.static_dir = Path(static_dir)
    return ThreadingHTTPServer((host, port), handler)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", required=True,
                        help="validated report JSON to serve")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8901)
    parser.add_argument("--reviews", default=None,
                        help="path for the manual-review store "
                             "(default: <report>.reviews.json)")
    parser.add_argument("--tokens", default=None,
                        help="JSON token map, or @path to a JSON file "
                             "(default: CHATKIT_TOKENS env var)")
    parser.add_argument("--static-dir", default=None)
    args = parser.parse_args(argv)

    if args.tokens:
        if args.tokens.startswith("@"):
            tokens = json.loads(Path(args.tokens[1:]).read_text())
        else:
            tokens = json.loads(args.tokens)
    else:
        tokens = load_tokens_from_env()
    review_path = args.reviews or (str(args.report) + ".reviews.json")
    server = create_server(args.report, tokens, review_path,
                           host=args.host, port=args.port,
                           static_dir=args.static_dir)
    print(f"ChatKit dashboard on http://{args.host}:{server.server_address[1]}/",
          file=sys.stderr)
    print(f"Serving report {args.report} (redacted, read-only).",
          file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()


if __name__ == "__main__":
    main()

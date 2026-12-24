"""GeminiClient resilience, checked against a local fake HTTP server."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from google.genai import errors

from app.ai.gemini import GeminiClient
from app.ai.schemas import DraftedEmail


@pytest.fixture
def fake_gemini(monkeypatch):
    statuses, requests = [], []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            code = statuses.pop(0)
            if code == 200:
                text = json.dumps({"subject": "Hi", "body": "Text"})
                payload = {"candidates": [{"content": {"role": "model", "parts": [{"text": text}]}}]}
            else:
                payload = {"error": {"code": code, "message": "nope", "status": "ERR"}}
            body = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    yield statuses, requests
    server.shutdown()
    server.server_close()


def test_overload_is_retried(fake_gemini):
    statuses, requests = fake_gemini
    statuses.extend([503, 200])
    draft, _ = GeminiClient(api_key="test").generate("p", DraftedEmail)
    assert draft.subject == "Hi"
    assert len(requests) == 2
    assert requests[0]["generationConfig"]["thinkingConfig"]["thinking_level"] == "MEDIUM"


def test_exhausted_quota_is_not_retried(fake_gemini):
    statuses, requests = fake_gemini
    statuses.extend([429, 200])
    with pytest.raises(errors.ClientError):
        GeminiClient(api_key="test").generate("p", DraftedEmail)
    assert len(requests) == 1

"""Offline HTTP fakes for brapi.dev and Tesouro Transparente tests."""

import json
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures" / "brapi"


def load_json(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def load_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=None):
        self.status_code = status_code
        self._payload = payload
        self.text = text if text is not None else json.dumps(payload or {})
        self.content = self.text.encode("utf-8")
        self.encoding = "utf-8"
        self.headers = {}

    def json(self):
        if self._payload is None:
            raise ValueError("No JSON object could be decoded")
        return self._payload


class FakeSession:
    """Records requests and replies from a queue or a routing function."""

    def __init__(self, responses=None, route=None):
        self.responses = list(responses or [])
        self.route = route
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None, **kwargs):
        self.calls.append(
            {
                "url": url,
                "params": dict(params or {}),
                "headers": dict(headers or {}),
            }
        )
        if isinstance(self.route, Exception):
            raise self.route
        if self.route is not None:
            return self.route(url, params or {})
        if not self.responses:
            raise AssertionError(f"Unexpected request to {url} {params}")
        nxt = self.responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

"""A tiny in-process Archal used by the offline lesson.

It speaks the same paths as the real control plane so the real client runs
unchanged. It is not a GitHub clone. It only knows the two calls the lesson makes.
"""

from __future__ import annotations

import json
from typing import Any

import httpx

OFFLINE_API_KEY = "archal_ws_offline_example"
SESSION_ID = "ses_offline"
API_BASE = "https://sandbox.example/v1/sessions/ses_offline/environments/github/api"
SCOPED_TOKEN = "scoped-demo-token"


class ScriptedArchal(httpx.BaseTransport):
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self._polls = 0
        self._baseline = {"repos": []}
        self._state = {"repos": []}
        self._destroyed = False

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        body = request.content.decode() if request.content else ""
        self.calls.append(
            {
                "method": request.method,
                "url": str(request.url),
                "headers": {key: value for key, value in request.headers.items()},
                "body": body,
            }
        )
        path = request.url.path
        if path == "/api/environments" and request.method == "GET":
            return _json(
                200,
                {
                    "schema": "archal.environment-catalog",
                    "version": 2,
                    "environments": [
                        _descriptor("github"),
                        _descriptor("slack"),
                        _descriptor("linear"),
                    ],
                },
            )
        if path == "/api/sessions" and request.method == "POST":
            return _json(201, _session(ready=False))
        if path == f"/api/sessions/{SESSION_ID}" and request.method == "GET":
            self._polls += 1
            return _json(200, _session(ready=self._polls >= 2))
        if path == f"/api/sessions/{SESSION_ID}" and request.method == "DELETE":
            self._destroyed = True
            return httpx.Response(204)
        if path.endswith("/state") and request.method == "GET":
            return _json(
                200,
                {
                    "schema": "archal.environment-state",
                    "version": 1,
                    "sessionId": SESSION_ID,
                    "environmentId": "github",
                    "state": json.loads(json.dumps(self._state)),
                },
            )
        if path.endswith("/state/diff") and request.method == "POST":
            before = json.loads(body)["before"]
            changed = before != self._state
            changes = []
            if changed:
                changes.append(
                    {
                        "op": "replace",
                        "path": "/repos",
                        "before": before.get("repos"),
                        "after": self._state["repos"],
                    }
                )
            return _json(
                200,
                {
                    "schema": "archal.environment-state-diff",
                    "version": 1,
                    "sessionId": SESSION_ID,
                    "environmentId": "github",
                    "beforeSha256": "0" * 64,
                    "afterSha256": "1" * 64 if changed else "0" * 64,
                    "changed": changed,
                    "totalChanges": len(changes),
                    "returnedChanges": len(changes),
                    "truncated": False,
                    "changes": changes,
                },
            )
        if path.endswith("/reset") and request.method == "POST":
            self._state = json.loads(json.dumps(self._baseline))
            return _json(200, {"status": "ready"})
        if path == "/v1/sessions/ses_offline/environments/github/api/user" and request.method == "GET":
            denied = _deny_workspace_key(request)
            if denied is not None:
                return denied
            return _json(200, {"login": "octocat"})
        if path == "/v1/sessions/ses_offline/environments/github/api/user/repos" and request.method == "POST":
            denied = _deny_workspace_key(request)
            if denied is not None:
                return denied
            repo = json.loads(body)
            self._state["repos"].append(repo)
            return _json(201, repo)
        return _json(404, {"message": f"script has no {request.method} {path}", "code": "missing"})


def _deny_workspace_key(request: httpx.Request) -> httpx.Response | None:
    authorization = request.headers.get("authorization", "")
    if OFFLINE_API_KEY in authorization or SCOPED_TOKEN not in authorization:
        return _json(401, {"message": "workspace key rejected on the data plane", "code": "unauthorized"})
    return None

def _descriptor(environment_id: str) -> dict[str, Any]:
    """One catalog entry, in the shape of Archal's v2 contract."""

    return {
        "id": environment_id,
        "name": environment_id.title(),
        "availability": "available",
        "startable": True,
        "launch": True,
        "transports": ["rest"],
        "certification": {
            "status": "healthy",
            "admission": "allow",
            "checkedAt": None,
            "evidenceSha256": None,
        },
        "state": {
            "readable": True,
            "writable": True,
            "resettable": True,
            "formats": ["json"],
            "contract": None,
        },
    }


def _session(*, ready: bool) -> dict[str, Any]:
    if ready:
        environment: dict[str, Any] = {
            "status": "ready",
            "apiBaseUrl": API_BASE,
            "mcpUrl": None,
            "credentials": {
                "kind": "provider",
                "expiresAt": "2026-11-11T12:00:00Z",
                "headers": {"authorization": f"Bearer {SCOPED_TOKEN}"},
            },
        }
        status = "ready"
    else:
        environment = {
            "status": "starting",
            "apiBaseUrl": None,
            "mcpUrl": None,
            "credentials": None,
        }
        status = "starting"
    return {
        "sessionId": SESSION_ID,
        "status": status,
        "environmentIds": ["github"],
        "environments": {"github": environment},
        "expiresAt": "2026-11-11T12:10:00Z",
    }


def _json(status: int, payload: dict[str, Any]) -> httpx.Response:
    return httpx.Response(status, json=payload)

"""A tiny in-process Archal shared by the offline lesson and the offline eval.

It speaks the same paths as the real control plane so the real client runs
unchanged. It is not a GitHub, Slack, or Linear clone. It only knows the calls
those two programs make, and it keeps one small state document per environment
so state diff and reset have something real to look at.
"""

from __future__ import annotations

import copy
import json
from typing import Any

import httpx

OFFLINE_API_KEY = "archal_ws_offline_example"
SESSION_ID = "ses_offline"
ENVIRONMENT_IDS = ("github", "slack", "linear")
BASELINE_STATE: dict[str, Any] = {
    "github": {"repos": []},
    "slack": {"channels": {"C-onboarding": {"messages": []}}},
    "linear": {"issues": []},
}


def api_base(environment_id: str) -> str:
    return f"https://sandbox.example/v1/sessions/{SESSION_ID}/environments/{environment_id}/api"


def scoped_token(environment_id: str) -> str:
    return f"scoped-{environment_id}-token"


class ScriptedArchal(httpx.BaseTransport):
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self._polls = 0
        self._requested = list(ENVIRONMENT_IDS)
        self._baseline = copy.deepcopy(BASELINE_STATE)
        self._state = copy.deepcopy(BASELINE_STATE)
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
        parts = [part for part in path.split("/") if part]

        if parts == ["api", "environments"] and request.method == "GET":
            return _json(200, _catalog())
        if parts == ["api", "sessions"] and request.method == "POST":
            payload = _loads(body)
            requested = payload.get("environments")
            if isinstance(requested, list) and requested:
                self._requested = [str(item) for item in requested]
            return _json(201, _session(ready=False, environments=self._requested))
        if parts[:3] == ["api", "sessions", SESSION_ID]:
            if len(parts) == 3 and request.method == "GET":
                self._polls += 1
                return _json(200, _session(ready=self._polls >= 2, environments=self._requested))
            if len(parts) == 3 and request.method == "DELETE":
                self._destroyed = True
                return httpx.Response(204)
            if parts[3:] == ["reset"] and request.method == "POST":
                self._state = copy.deepcopy(self._baseline)
                return _json(200, {"status": "ready"})
            if len(parts) >= 6 and parts[3] == "environments" and parts[5] == "state":
                return self._state_route(parts, body, request.method)
        if len(parts) >= 6 and parts[:4] == ["v1", "sessions", SESSION_ID, "environments"] and parts[5] == "api":
            return self._provider_route(parts[4], parts[6:], body, request.method, request)
        return _json(404, {"message": f"script has no {request.method} {path}", "code": "missing"})

    def _state_route(self, parts: list[str], body: str, method: str) -> httpx.Response:
        environment_id = parts[4]
        if environment_id not in self._state:
            return _json(404, {"message": f"no environment {environment_id}", "code": "missing"})
        if len(parts) == 6 and method == "GET":
            return _json(200, _state(environment_id, self._state[environment_id]))
        if parts[6:] == ["diff"] and method == "POST":
            before = _loads(body).get("before")
            changes = diff(before, self._state[environment_id])
            return _json(200, _diff(environment_id, changed=bool(changes), changes=changes))
        return _json(404, {"message": f"script has no {method} {'/'.join(parts)}", "code": "missing"})

    def _provider_route(
        self,
        environment_id: str,
        rest: list[str],
        body: str,
        method: str,
        request: httpx.Request,
    ) -> httpx.Response:
        denied = _deny_workspace_key(request, environment_id)
        if denied is not None:
            return denied
        route = "/" + "/".join(rest)
        payload = _loads(body)

        if environment_id == "github":
            if route == "/user" and method == "GET":
                return _json(200, {"login": "octocat"})
            if route == "/user/repos" and method == "POST":
                name = str(payload.get("name") or "").strip()
                if not name:
                    return _json(422, {"message": "Repository name is required.", "code": "unprocessable"})
                repo = {"id": f"repo-{len(self._state['github']['repos']) + 1}", "name": name}
                self._state["github"]["repos"].append(repo)
                return _json(201, repo)
        if environment_id == "slack":
            if route == "/chat.postMessage" and method == "POST":
                text = str(payload.get("text") or "")
                if not text:
                    return _json(400, {"ok": False, "error": "no_text"})
                channel = str(payload.get("channel") or "C-onboarding")
                messages = self._state["slack"]["channels"].setdefault(channel, {"messages": []})["messages"]
                messages.append({"user": "U-agent", "text": text})
                return _json(200, {"ok": True, "channel": channel, "ts": f"0.{len(messages)}"})
        if environment_id == "linear":
            if route == "/graphql" and method == "POST":
                title = str((payload.get("variables") or {}).get("title") or "").strip()
                if not title:
                    return _json(200, {"errors": [{"message": "title is required"}]})
                issue = {"id": f"ISS-{len(self._state['linear']['issues']) + 1}", "title": title}
                self._state["linear"]["issues"].append(issue)
                return _json(200, {"data": {"issueCreate": {"success": True, "issue": issue}}})
        return _json(404, {"message": f"script has no {method} {route} in {environment_id}", "code": "missing"})


def diff(before: Any, after: Any, path: str = "") -> list[dict[str, Any]]:
    """Changes between two state documents, coarsest first.

    Containers are compared as a whole, so a changed list reports one replace
    at its own path rather than one entry per element. Real Archal may report
    finer paths; scoring in archal_eval matches by path prefix for that reason.
    """

    if type(before) is not type(after):
        return [{"op": "replace", "path": path or "/", "before": before, "after": after}]
    if isinstance(before, dict) and isinstance(after, dict):
        changes: list[dict[str, Any]] = []
        for key in before:
            if key not in after:
                changes.append({"op": "remove", "path": f"{path}/{key}", "before": before[key]})
        for key in after:
            if key not in before:
                changes.append({"op": "add", "path": f"{path}/{key}", "after": after[key]})
            else:
                changes.extend(diff(before[key], after[key], f"{path}/{key}"))
        return changes
    if before != after:
        return [{"op": "replace", "path": path or "/", "before": before, "after": after}]
    return []


def _deny_workspace_key(request: httpx.Request, environment_id: str) -> httpx.Response | None:
    authorization = request.headers.get("authorization", "")
    if OFFLINE_API_KEY in authorization or scoped_token(environment_id) not in authorization:
        return _json(401, {"message": "workspace key rejected on the data plane", "code": "unauthorized"})
    return None


def _catalog() -> dict[str, Any]:
    return {
        "schema": "archal.environment-catalog",
        "version": 2,
        "environments": [_descriptor(environment_id) for environment_id in ENVIRONMENT_IDS],
    }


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


def _session(*, ready: bool, environments: list[str]) -> dict[str, Any]:
    described: dict[str, Any] = {}
    for environment_id in environments:
        if ready:
            described[environment_id] = {
                "status": "ready",
                "apiBaseUrl": api_base(environment_id),
                "mcpUrl": None,
                "credentials": {
                    "kind": "provider",
                    "expiresAt": "2026-11-11T12:00:00Z",
                    "headers": {"authorization": f"Bearer {scoped_token(environment_id)}"},
                },
            }
        else:
            described[environment_id] = {
                "status": "starting",
                "apiBaseUrl": None,
                "mcpUrl": None,
                "credentials": None,
            }
    return {
        "sessionId": SESSION_ID,
        "status": "ready" if ready else "starting",
        "environmentIds": list(environments),
        "environments": described,
        "expiresAt": "2026-11-11T12:10:00Z",
    }


def _state(environment_id: str, value: Any) -> dict[str, Any]:
    return {
        "schema": "archal.environment-state",
        "version": 1,
        "sessionId": SESSION_ID,
        "environmentId": environment_id,
        "state": copy.deepcopy(value),
    }


def _diff(environment_id: str, *, changed: bool, changes: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "schema": "archal.environment-state-diff",
        "version": 1,
        "sessionId": SESSION_ID,
        "environmentId": environment_id,
        "beforeSha256": "0" * 64,
        "afterSha256": "1" * 64 if changed else "0" * 64,
        "changed": changed,
        "totalChanges": len(changes),
        "returnedChanges": len(changes),
        "truncated": False,
        "changes": changes,
    }


def _loads(body: str) -> dict[str, Any]:
    try:
        value = json.loads(body)
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _json(status: int, payload: dict[str, Any]) -> httpx.Response:
    return httpx.Response(status, json=payload)

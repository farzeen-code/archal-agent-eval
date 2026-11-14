"""Contract tests against a fake transport. No network and no Archal account."""

from __future__ import annotations

import json

import httpx
import pytest

from archal_client import ArchalClient, ArchalError
from archal_client.client import _parse_session

KEY = "archal_ws_test_key"
BASE = "https://sandbox.example/v1/sessions/ses_test/environments/github/api"


class Router(httpx.BaseTransport):
    def __init__(self, handlers):
        self.handlers = handlers
        self.calls = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        body = request.content.decode() if request.content else ""
        self.calls.append((request.method, request.url.path, dict(request.headers), body))
        for method, path, responder in self.handlers:
            if request.method == method and request.url.path == path:
                return responder(request)
        return httpx.Response(404, json={"message": "missing", "code": "missing"})


def _session(status: str, *, ready: bool) -> dict:
    if ready:
        environment = {
            "status": "ready",
            "apiBaseUrl": BASE,
            "mcpUrl": None,
            "credentials": {
                "kind": "provider",
                "expiresAt": "2026-11-11T12:00:00Z",
                "headers": {"authorization": "Bearer scoped-token"},
            },
        }
    else:
        environment = {
            "status": "starting",
            "apiBaseUrl": None,
            "mcpUrl": None,
            "credentials": None,
        }
    return {
        "sessionId": "ses_test",
        "status": status,
        "environmentIds": ["github"],
        "environments": {"github": environment},
        "expiresAt": "2026-11-11T12:10:00Z",
    }


def test_create_sends_idempotency_key_and_does_not_wait() -> None:
    transport = Router(
        [("POST", "/api/sessions", lambda request: httpx.Response(201, json=_session("starting", ready=False)))]
    )
    with ArchalClient(KEY, transport=transport, sleeper=lambda seconds: None) as client:
        session = client.create_session(["github"], ttl_seconds=600, idempotency_key="ci-run-1")

    method, path, headers, body = transport.calls[0]
    assert method == "POST"
    assert path == "/api/sessions"
    assert headers["idempotency-key"] == "ci-run-1"
    assert KEY in headers["authorization"]
    assert json.loads(body) == {"environments": ["github"], "ttlSeconds": 600}
    assert session.status == "starting"
    assert session.environments["github"].api_base_url is None


def test_wait_polls_until_ready_and_stops_on_failed() -> None:
    polls = {"n": 0}

    def inspect(request: httpx.Request) -> httpx.Response:
        polls["n"] += 1
        if polls["n"] == 1:
            return httpx.Response(200, json=_session("starting", ready=False))
        return httpx.Response(200, json=_session("ready", ready=True))

    transport = Router([("GET", "/api/sessions/ses_test", inspect)])
    with ArchalClient(KEY, transport=transport, sleeper=lambda seconds: None) as client:
        ready = client.wait_until_ready("ses_test", timeout_seconds=5)

    assert ready.ready()
    assert polls["n"] == 2

    failed = Router(
        [("GET", "/api/sessions/ses_test", lambda request: httpx.Response(200, json=_session("failed", ready=False)))]
    )
    with ArchalClient(KEY, transport=failed, sleeper=lambda seconds: None) as client:
        with pytest.raises(ArchalError) as caught:
            client.wait_until_ready("ses_test", timeout_seconds=5)
    assert caught.value.code == "failed"


def test_provider_call_uses_scoped_headers_and_rejects_the_workspace_key() -> None:
    def user(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer scoped-token"
        assert KEY not in request.headers["authorization"]
        return httpx.Response(200, json={"login": "octocat"})

    transport = Router([("GET", "/v1/sessions/ses_test/environments/github/api/user", user)])
    session = _parse_session(_session("ready", ready=True))
    with ArchalClient(KEY, transport=transport) as client:
        response = client.call_environment(session, "github", "GET", "/user")
        with pytest.raises(ArchalError):
            client.call_environment(
                session,
                "github",
                "GET",
                "/user",
                headers={"X-Archal-Key": KEY},
            )
        with pytest.raises(ArchalError):
            client.call_environment(session, "github", "GET", "/user/../admin")

    assert response.status_code == 200
    assert response.body == {"login": "octocat"}
    assert transport.calls[0][0] == "GET"


def test_diff_sends_the_inner_state_only() -> None:
    def diff(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert payload["source"] == "explicit"
        assert payload["before"] == {"repos": []}
        assert "schema" not in payload["before"]
        return httpx.Response(
            200,
            json={
                "schema": "archal.environment-state-diff",
                "version": 1,
                "sessionId": "ses_test",
                "environmentId": "github",
                "beforeSha256": "a" * 64,
                "afterSha256": "b" * 64,
                "changed": True,
                "totalChanges": 1,
                "returnedChanges": 1,
                "truncated": False,
                "changes": [{"op": "add", "path": "/repos/0"}],
            },
        )

    transport = Router(
        [("POST", "/api/sessions/ses_test/environments/github/state/diff", diff)]
    )
    with ArchalClient(KEY, transport=transport) as client:
        result = client.diff_state("ses_test", "github", {"repos": []})
    assert result.changed
    assert result.changes[0]["path"] == "/repos/0"


def test_sandbox_destroys_when_readiness_fails() -> None:
    destroyed = {"n": 0}

    def destroy(request: httpx.Request) -> httpx.Response:
        destroyed["n"] += 1
        return httpx.Response(204)

    transport = Router(
        [
            ("POST", "/api/sessions", lambda request: httpx.Response(201, json=_session("starting", ready=False))),
            ("GET", "/api/sessions/ses_test", lambda request: httpx.Response(200, json=_session("failed", ready=False))),
            ("DELETE", "/api/sessions/ses_test", destroy),
        ]
    )
    with ArchalClient(KEY, transport=transport, sleeper=lambda seconds: None) as client:
        with pytest.raises(ArchalError):
            with client.sandbox(["github"], idempotency_key="sandbox-1"):
                raise AssertionError("ready sandbox should not be yielded")
    assert destroyed["n"] == 1


def test_control_plane_error_preserves_code() -> None:
    transport = Router(
        [
            (
                "POST",
                "/api/sessions",
                lambda request: httpx.Response(
                    402,
                    json={"message": "credit exhausted", "code": "billing", "requestId": "req_1"},
                ),
            )
        ]
    )
    with ArchalClient(KEY, transport=transport) as client:
        with pytest.raises(ArchalError) as caught:
            client.create_session(["github"])
    assert caught.value.status_code == 402
    assert caught.value.code == "billing"
    assert caught.value.request_id == "req_1"


def test_tls_failure_becomes_a_clear_error() -> None:
    class Broken(httpx.BaseTransport):
        def handle_request(self, request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError(
                "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed",
                request=request,
            )

    with ArchalClient(KEY, transport=Broken()) as client:
        with pytest.raises(ArchalError) as caught:
            client.list_environments()
    assert caught.value.code == "tls"
    assert "never left this machine" in str(caught.value)


def test_ready_needs_session_status_ready_or_running() -> None:
    body = _session("starting", ready=True)
    assert not _parse_session(body).ready()
    body["status"] = "running"
    assert _parse_session(body).ready()


def test_destroy_and_reset_match_the_typescript_client() -> None:
    transport = Router(
        [
            ("POST", "/api/sessions/ses_test/reset", lambda request: httpx.Response(200, json={"status": "ready"})),
            ("DELETE", "/api/sessions/ses_test", lambda request: httpx.Response(204)),
        ]
    )
    with ArchalClient(KEY, transport=transport) as client:
        client.reset_session("ses_test")
        client.destroy_session("ses_test")

    _, _, reset_headers, reset_body = transport.calls[0]
    assert json.loads(reset_body) == {}
    assert reset_headers["content-type"] == "application/json"
    _, _, destroy_headers, _ = transport.calls[1]
    assert destroy_headers["idempotency-key"].startswith("archal-destroy-")


def test_ids_are_escaped_in_lifecycle_paths() -> None:
    seen = []

    class Capture(httpx.BaseTransport):
        def handle_request(self, request: httpx.Request) -> httpx.Response:
            seen.append(request.url.raw_path.decode())
            return httpx.Response(404, json={"message": "missing"})

    with ArchalClient(KEY, transport=Capture()) as client:
        with pytest.raises(ArchalError):
            client.get_state("ses/../x", "github")
    assert seen == ["/api/sessions/ses%2F..%2Fx/environments/github/state"]

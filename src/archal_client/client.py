"""Control-plane calls for one Archal workspace key.

Read this file top to bottom with the lesson. Each public method is one
documented HTTP call. Nothing here starts an agent or scores a run.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from archal_client.errors import ArchalError
from archal_client.models import (
    EnvironmentConnection,
    ProviderResponse,
    Session,
    StateDiff,
    StateSnapshot,
)

# Temporary: api.archal.ai's TLS certificate expired 2026-10-25. The documented host is api.archal.ai.
DEFAULT_BASE_URL = "https://archal.ai"
_TERMINAL = {"failed", "ended", "expired"}
_PROVIDER_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"}
# Headers a caller must not use to smuggle the workspace key onto the data plane.
_BLOCKED_CALLER_HEADERS = {"authorization", "x-archal-key"}


class ArchalClient:
    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 30.0,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        if not api_key or not api_key.strip():
            raise ValueError("api_key is required. Create one in the Archal dashboard.")
        self._api_key = api_key.strip()
        self._sleeper = sleeper
        self._http = httpx.Client(
            base_url=base_url.rstrip("/"),
            transport=transport,
            timeout=timeout,
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> ArchalClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def list_environments(self) -> dict[str, Any]:
        """GET /api/environments. Catalog, not a sandbox. This does not bill."""

        body = self._lifecycle("GET", "/api/environments")
        if not isinstance(body, dict):
            raise ArchalError("Environment catalog was not a JSON object.", body=body)
        return body

    def create_session(
        self,
        environments: list[str],
        *,
        ttl_seconds: int = 600,
        initial_state: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> Session:
        """POST /api/sessions. Returns as soon as Archal accepts the create.

        The sandbox may still be `starting`, with null URLs. Call
        `wait_until_ready` before any provider call. `Idempotency-Key` is
        required by the API: the same key and the same body replay the same
        create; the same key and a different body is a 409.
        """

        if not environments:
            raise ValueError("Choose at least one environment.")
        if not 1 <= ttl_seconds <= 14400:
            raise ValueError("ttl_seconds must be between 1 and 14400.")
        key = idempotency_key or f"archal-learn-{uuid.uuid4()}"
        if not 1 <= len(key) <= 200:
            raise ValueError("Idempotency-Key must be 1 to 200 characters.")

        payload: dict[str, Any] = {
            "environments": list(environments),
            "ttlSeconds": ttl_seconds,
        }
        if initial_state is not None:
            payload["initialState"] = initial_state

        body = self._lifecycle(
            "POST",
            "/api/sessions",
            json=payload,
            headers={"Idempotency-Key": key},
        )
        session = _parse_session(body)
        session.idempotency_key = key
        return session

    def get_session(self, session_id: str) -> Session:
        """GET /api/sessions/{sessionId}."""

        body = self._lifecycle("GET", _session_path(session_id))
        return _parse_session(body)

    def wait_until_ready(
        self,
        session_id: str,
        *,
        timeout_seconds: float = 180.0,
        poll_seconds: float = 0.5,
    ) -> Session:
        """Poll until every environment is ready, or the sandbox has failed.

        Cold start is free. Billing starts when an environment is ready.
        """

        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive.")
        deadline = time.monotonic() + timeout_seconds
        delay = poll_seconds
        latest: Session | None = None
        while True:
            latest = self.get_session(session_id)
            if latest.status in _TERMINAL:
                raise ArchalError(
                    f"Sandbox {session_id} entered status {latest.status!r} before it was ready.",
                    code=latest.status,
                    body=latest.raw,
                )
            if latest.ready():
                return latest
            if time.monotonic() >= deadline:
                raise ArchalError(
                    f"Sandbox {session_id} was still {latest.status!r} after {timeout_seconds:.0f}s.",
                    code="timeout",
                    body=latest.raw,
                )
            self._sleeper(delay)
            delay = min(delay * 2, 2.0)

    def call_environment(
        self,
        session: Session,
        environment_id: str,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        headers: Mapping[str, str] | None = None,
        timeout: float = 15.0,
    ) -> ProviderResponse:
        """Call provider-shaped REST with the sandbox's scoped headers.

        The workspace key is not attached. A caller header that carries that
        key, or that tries to replace `authorization`, is rejected here.
        A provider 4xx comes back as `ProviderResponse` and does not raise.
        """

        verb = method.upper()
        if verb not in _PROVIDER_METHODS:
            raise ValueError(f"Unsupported provider method {method!r}.")
        connection = session.connection(environment_id)
        if not connection.ready:
            raise ArchalError(
                f"{environment_id} is {connection.status!r}, so it has no data-plane URL yet.",
                code=connection.status,
            )

        url = _provider_url(connection.api_base_url or "", path)
        outbound = {key.lower(): value for key, value in connection.headers.items()}
        if headers:
            for name, value in headers.items():
                lowered = name.lower()
                if lowered in _BLOCKED_CALLER_HEADERS or lowered in outbound:
                    raise ArchalError(
                        f"Refusing caller header {name!r}. Provider auth comes from the sandbox connection."
                    )
                if self._api_key in value:
                    raise ArchalError(
                        "Refusing to send the workspace key to an environment URL."
                    )
                outbound[lowered] = value
        if any(self._api_key in value for value in outbound.values()):
            raise ArchalError("Refusing to send the workspace key to an environment URL.")
        if json_body is not None and "content-type" not in outbound:
            outbound["content-type"] = "application/json"

        response = self._request(
            verb, url, json=json_body, headers=outbound, timeout=timeout
        )
        return ProviderResponse(
            status_code=response.status_code,
            body=_decode_body(response),
            headers={key: value for key, value in response.headers.items()},
        )

    def get_state(self, session_id: str, environment_id: str) -> StateSnapshot:
        """GET .../state. Keep `snapshot.state`. The diff API wants that inner value."""

        body = self._lifecycle("GET", _state_path(session_id, environment_id))
        if "state" not in body:
            raise ArchalError("State response had no state field.", body=body)
        return StateSnapshot(
            schema=str(body.get("schema", "")),
            version=int(body.get("version", 0)),
            session_id=str(body.get("sessionId", session_id)),
            environment_id=str(body.get("environmentId", environment_id)),
            state=body["state"],
            raw=body,
        )

    def diff_state(
        self,
        session_id: str,
        environment_id: str,
        before: Any,
        *,
        max_changes: int = 100,
    ) -> StateDiff:
        """POST .../state/diff against an explicit snapshot you captured.

        Archal does not keep a hidden before-image for you. Pass `snapshot.state`,
        not the envelope wrapped around it.
        """

        if not 1 <= max_changes <= 1000:
            raise ValueError("max_changes must be between 1 and 1000.")
        body = self._lifecycle(
            "POST",
            _state_path(session_id, environment_id) + "/diff",
            json={"source": "explicit", "before": before, "maxChanges": max_changes},
        )
        return StateDiff(
            changed=bool(body["changed"]),
            total_changes=int(body["totalChanges"]),
            returned_changes=int(body["returnedChanges"]),
            truncated=bool(body["truncated"]),
            changes=list(body["changes"]),
            before_sha256=str(body["beforeSha256"]),
            after_sha256=str(body["afterSha256"]),
            raw=body,
        )

    def reset_session(self, session_id: str) -> dict[str, Any]:
        """POST /api/sessions/{sessionId}/reset. Restores the declared baseline."""

        return self._lifecycle("POST", _session_path(session_id) + "/reset", json={})

    def destroy_session(self, session_id: str) -> None:
        """DELETE /api/sessions/{sessionId}. Normal cleanup. TTL is the backup.

        Without `Prefer: respond-async` the call returns after teardown.
        """

        self._lifecycle(
            "DELETE",
            _session_path(session_id),
            headers={"Idempotency-Key": f"archal-destroy-{uuid.uuid4()}"},
        )

    @contextmanager
    def sandbox(
        self,
        environments: list[str],
        *,
        ttl_seconds: int = 600,
        initial_state: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        timeout_seconds: float = 180.0,
    ) -> Iterator[Session]:
        """Create, wait, yield the ready session, destroy on the way out.

        If readiness fails, destroy is still attempted and the readiness error
        is the one that propagates.
        """

        created = self.create_session(
            environments,
            ttl_seconds=ttl_seconds,
            initial_state=initial_state,
            idempotency_key=idempotency_key,
        )
        try:
            ready = self.wait_until_ready(created.session_id, timeout_seconds=timeout_seconds)
        except Exception:
            self._destroy_quietly(created.session_id)
            raise
        ready.idempotency_key = created.idempotency_key
        try:
            yield ready
        finally:
            self.destroy_session(created.session_id)

    def _destroy_quietly(self, session_id: str) -> None:
        try:
            self.destroy_session(session_id)
        except ArchalError:
            return

    def _lifecycle(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        headers: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        outbound = {"authorization": f"Bearer {self._api_key}"}
        if headers:
            outbound.update({key.lower(): value for key, value in headers.items()})
        response = self._request(method, path, json=json, headers=outbound)
        if response.status_code >= 400:
            raise _error_from_response(response)
        return _decode_object(response)

    def _request(
        self,
        method: str,
        url: str,
        *,
        json: Any = None,
        headers: Mapping[str, str],
        timeout: float | None = None,
    ) -> httpx.Response:
        """One HTTP call, with transport failures turned into ArchalError."""

        try:
            if timeout is None:
                return self._http.request(method, url, json=json, headers=headers)
            return self._http.request(method, url, json=json, headers=headers, timeout=timeout)
        except httpx.RequestError as exc:
            raise _transport_error(exc, str(self._http.base_url.host)) from exc


def _session_path(session_id: str) -> str:
    return f"/api/sessions/{quote(session_id, safe='')}"


def _state_path(session_id: str, environment_id: str) -> str:
    return f"{_session_path(session_id)}/environments/{quote(environment_id, safe='')}/state"


def _parse_session(body: dict[str, Any]) -> Session:
    environments: dict[str, EnvironmentConnection] = {}
    raw_envs = body.get("environments") or {}
    if not isinstance(raw_envs, dict):
        raise ArchalError("Session environments was not an object.", body=body)
    for env_id, payload in raw_envs.items():
        environments[str(env_id)] = _parse_environment(str(env_id), payload)
    return Session(
        session_id=str(body["sessionId"]),
        status=str(body["status"]),
        environment_ids=[str(item) for item in body.get("environmentIds") or []],
        environments=environments,
        expires_at=str(body.get("expiresAt", "")),
        raw=body,
    )


def _parse_environment(environment_id: str, payload: Any) -> EnvironmentConnection:
    if not isinstance(payload, dict):
        raise ArchalError(f"Environment {environment_id} was not an object.", body=payload)
    credentials = payload.get("credentials") or {}
    header_map = credentials.get("headers") if isinstance(credentials, dict) else None
    headers = (
        {str(key): str(value) for key, value in header_map.items()}
        if isinstance(header_map, dict)
        else {}
    )
    expires_at = credentials.get("expiresAt") if isinstance(credentials, dict) else None
    return EnvironmentConnection(
        environment_id=environment_id,
        status=str(payload.get("status", "")),
        api_base_url=payload.get("apiBaseUrl"),
        mcp_url=payload.get("mcpUrl"),
        headers=headers,
        expires_at=str(expires_at) if expires_at else None,
    )


def _provider_url(api_base_url: str, path: str) -> str:
    if path.startswith(("http://", "https://", "//")):
        raise ArchalError("Provider path must be a path on the sandbox base URL, not a full URL.")
    query = ""
    if "?" in path:
        path, raw_query = path.split("?", 1)
        if ".." in raw_query:
            raise ArchalError("Provider path cannot escape the environment base URL.")
        query = "?" + raw_query
    parts = [segment for segment in path.split("/") if segment != ""]
    if ".." in parts or any("\\" in segment for segment in parts):
        raise ArchalError("Provider path cannot escape the environment base URL.")
    suffix = "" if not parts else "/" + "/".join(parts)
    base = api_base_url.rstrip("/")
    parsed = urlsplit(base)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ArchalError("Environment apiBaseUrl was not an absolute http(s) URL.")
    return f"{base}{suffix}{query}"


def _decode_body(response: httpx.Response) -> Any:
    if response.status_code == 204 or not response.content:
        return None
    content_type = response.headers.get("content-type", "")
    if "json" in content_type:
        return response.json()
    return response.text


def _decode_object(response: httpx.Response) -> dict[str, Any]:
    if response.status_code == 204 or not response.content:
        return {}
    body = response.json()
    if not isinstance(body, dict):
        raise ArchalError(
            "Lifecycle response was not a JSON object.",
            status_code=response.status_code,
            body=body,
        )
    return body


def _transport_error(exc: httpx.RequestError, host: str) -> ArchalError:
    text = str(exc)
    lowered = text.lower()
    if "certificate" in lowered or "ssl" in lowered:
        return ArchalError(
            f"TLS certificate check failed for {host}. The request never left "
            "this machine, so nothing was created and nothing was billed.",
            code="tls",
            body=text,
        )
    return ArchalError(f"Could not reach {host}: {text}", code="network", body=text)


def _error_from_response(response: httpx.Response) -> ArchalError:
    try:
        body = response.json()
    except ValueError:
        body = response.text
    message = response.reason_phrase
    code = None
    request_id = response.headers.get("x-request-id")
    if isinstance(body, dict):
        message = str(body.get("message") or body.get("error") or message)
        code = body.get("code")
        request_id = str(body.get("requestId") or request_id or "") or None
    return ArchalError(
        f"Archal {response.status_code}: {message}",
        status_code=response.status_code,
        code=str(code) if code else None,
        request_id=request_id,
        body=body,
    )

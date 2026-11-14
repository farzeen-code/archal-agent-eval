"""The few objects the lesson needs to hold onto between steps."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class EnvironmentConnection:
    """One provider inside a sandbox, after Archal has described it.

    `headers` is the short-lived provider credential. It is the only
    credential the data plane will accept. It is not the workspace key.
    """

    environment_id: str
    status: str
    api_base_url: str | None
    mcp_url: str | None
    headers: dict[str, str]
    expires_at: str | None

    @property
    def ready(self) -> bool:
        return self.status == "ready" and bool(self.api_base_url) and bool(self.headers)


@dataclass
class Session:
    """A sandbox. Archal's API calls this a session. `session_id` is the id."""

    session_id: str
    status: str
    environment_ids: list[str]
    environments: dict[str, EnvironmentConnection]
    expires_at: str
    raw: dict[str, Any] = field(repr=False)
    idempotency_key: str | None = None

    @property
    def alive(self) -> bool:
        """Docs mention `alive`. The published create schema does not require it.

        Missing means "the server did not say otherwise."
        """

        value = self.raw.get("alive", True)
        return bool(value)

    def connection(self, environment_id: str) -> EnvironmentConnection:
        try:
            return self.environments[environment_id]
        except KeyError as exc:
            known = ", ".join(self.environment_ids) or "(none)"
            raise KeyError(
                f"Session {self.session_id} has no {environment_id!r} environment. Known: {known}."
            ) from exc

    def ready(self) -> bool:
        if self.status not in {"ready", "running"}:
            return False
        if not self.alive:
            return False
        if not self.environment_ids:
            return False
        return all(self.environments[env_id].ready for env_id in self.environment_ids)


@dataclass
class StateSnapshot:
    """Envelope from GET .../state. `state` is the provider document to diff."""

    schema: str
    version: int
    session_id: str
    environment_id: str
    state: Any
    raw: dict[str, Any] = field(repr=False)


@dataclass
class StateDiff:
    changed: bool
    total_changes: int
    returned_changes: int
    truncated: bool
    changes: list[dict[str, Any]]
    before_sha256: str
    after_sha256: str
    raw: dict[str, Any] = field(repr=False)


@dataclass
class ProviderResponse:
    """A data-plane result. Status and body stay provider-shaped."""

    status_code: int
    body: Any
    headers: dict[str, str]

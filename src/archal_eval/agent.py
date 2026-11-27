"""The narrow door an agent under test is allowed to use.

An agent gets provider REST inside the sandbox and nothing else. Reading
state, diffing it and resetting stay on the judge's side of the wall: they
need the workspace key, and that key never leaves the control-plane client.

This is a boundary in Python, not a security sandbox. Anything you do not
trust belongs in its own process with its own network rules.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from archal_client import ArchalClient, ProviderResponse, Session


@dataclass(frozen=True)
class Call:
    """One provider call, as the toolbox actually made it."""

    environment_id: str
    method: str
    path: str
    status_code: int

    @property
    def ok(self) -> bool:
        return self.status_code < 400


class Toolbox:
    """What the agent holds. It has no state, diff, reset or session tools."""

    def __init__(self, client: ArchalClient, session: Session) -> None:
        self._client = client
        self._session = session
        self.calls: list[Call] = []

    @property
    def environments(self) -> tuple[str, ...]:
        return tuple(self._session.environment_ids)

    def call(
        self,
        environment_id: str,
        method: str,
        path: str,
        json_body: Any = None,
    ) -> ProviderResponse:
        response = self._client.call_environment(
            self._session, environment_id, method, path, json_body=json_body
        )
        self.calls.append(
            Call(
                environment_id=environment_id,
                method=method.upper(),
                path=path,
                status_code=response.status_code,
            )
        )
        return response


class Agent(Protocol):
    """Anything that can act through a Toolbox: a model, a script, a person."""

    name: str

    def run(self, toolbox: Toolbox) -> None: ...

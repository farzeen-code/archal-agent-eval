"""Errors from Archal's control plane or from this client refusing a bad call."""

from __future__ import annotations

from typing import Any


class ArchalError(Exception):
    """A lifecycle call was rejected, or a sandbox reached a terminal status.

    Provider data-plane calls do not raise this for a GitHub 422 or similar.
    Those stay ordinary HTTP results so a score can record them.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str | None = None,
        request_id: str | None = None,
        body: Any = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.request_id = request_id
        self.body = body

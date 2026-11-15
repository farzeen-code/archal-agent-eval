"""The lesson's catalog check. No network, no input()."""

from __future__ import annotations

import httpx

from archal_learn.lesson import startable_ids
from archal_learn.script import ScriptedArchal


def test_startable_ids_reads_the_catalog_flag() -> None:
    catalog = {
        "environments": [
            {"id": "github", "startable": True},
            {"id": "slack", "startable": False},
            {"id": "linear", "startable": True},
        ]
    }
    assert startable_ids(catalog) == ["github", "linear"]


def test_startable_ids_tolerates_an_unexpected_catalog() -> None:
    assert startable_ids({}) == []
    assert startable_ids({"environments": None}) == []
    assert startable_ids({"environments": ["github"]}) == []


def test_scripted_catalog_reports_startable_environments() -> None:
    response = ScriptedArchal().handle_request(
        httpx.Request("GET", "https://api.archal.ai/api/environments")
    )
    assert startable_ids(response.json()) == ["github", "slack", "linear"]

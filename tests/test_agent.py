"""The toolbox is the agent's only door, and the scorer separates good from bad."""

from __future__ import annotations

from archal_client import ArchalClient
from archal_eval import (
    CAREFUL,
    FORGETFUL,
    OVERREACH,
    TRIAGE,
    ScriptedAgent,
    Step,
    Toolbox,
    run_scenario,
)
from archal_learn.script import OFFLINE_API_KEY, ScriptedArchal

JUDGE_TOOLS = {
    "create_session",
    "destroy_session",
    "diff_state",
    "get_state",
    "list_environments",
    "reset_session",
    "wait_until_ready",
}


def _client(transport: ScriptedArchal) -> ArchalClient:
    return ArchalClient(OFFLINE_API_KEY, transport=transport, sleeper=lambda seconds: None)


def test_the_toolbox_has_no_judge_tools() -> None:
    with _client(ScriptedArchal()) as client:
        with client.sandbox(list(TRIAGE.environments), timeout_seconds=5) as session:
            toolbox = Toolbox(client, session)
            assert JUDGE_TOOLS.isdisjoint(dir(toolbox))
            assert toolbox.environments == TRIAGE.environments

            toolbox.call("github", "GET", "/user")
    assert toolbox.calls[0].method == "GET"
    assert toolbox.calls[0].ok


def test_careful_agent_passes_the_scenario() -> None:
    with _client(ScriptedArchal()) as client:
        report = run_scenario(client, agent=CAREFUL)

    assert report.ok
    assert report.agent == "careful"
    assert [call.environment_id for call in report.calls] == ["github", "slack", "linear"]
    assert report.restored


def test_forgetful_agent_fails_only_the_app_it_forgot() -> None:
    with _client(ScriptedArchal()) as client:
        report = run_scenario(client, agent=FORGETFUL)

    assert [score.ok for score in report.scores] == [True, False, True]
    assert report.scores[1].missing == ("/channels/C-onboarding/messages",)
    assert len(report.calls) == 2
    assert report.restored
    assert not report.ok


def test_overreach_agent_is_flagged_at_the_extra_path() -> None:
    with _client(ScriptedArchal()) as client:
        report = run_scenario(client, agent=OVERREACH)

    assert report.scores[1].unexpected == ("/channels/C-random",)
    assert len(report.calls) == 4
    assert not report.ok


def test_an_agent_call_that_fails_is_recorded_not_raised() -> None:
    nameless = ScriptedAgent(
        (Step("github", "Create a repository with no name", "POST", "/user/repos", {"private": True}),),
        name="nameless",
    )
    with _client(ScriptedArchal()) as client:
        report = run_scenario(client, agent=nameless)

    assert report.calls[0].status_code == 422
    assert report.scores[0].missing == ("/repos",)
    assert report.restored
    assert not report.ok

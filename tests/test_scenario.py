"""Scenario scoring against the offline fake. No network and no input()."""

from __future__ import annotations

from typing import Any

import httpx

from archal_client import ArchalClient
from archal_eval import TRIAGE, Expectation, Scenario, Step, run_scenario
from archal_learn.script import BASELINE_STATE, OFFLINE_API_KEY, ScriptedArchal


def _client(transport: httpx.BaseTransport) -> ArchalClient:
    return ArchalClient(OFFLINE_API_KEY, transport=transport, sleeper=lambda seconds: None)


def test_triage_scenario_passes_every_environment_offline() -> None:
    script = ScriptedArchal()
    with _client(script) as client:
        report = run_scenario(client)

    assert report.ok
    assert report.agent == "scripted"
    assert [score.environment_id for score in report.scores] == ["github", "slack", "linear"]
    assert all(score.ok and score.touched for score in report.scores)
    assert [call.status_code for call in report.calls] == [201, 200, 200]
    assert report.restored


def test_workspace_key_never_reaches_a_sandbox_url() -> None:
    script = ScriptedArchal()
    with _client(script) as client:
        assert run_scenario(client).ok

    data_plane = [call for call in script.calls if "/v1/" in call["url"]]
    assert len(data_plane) == len(TRIAGE.steps)
    for call in data_plane:
        assert call["headers"]["authorization"].startswith("Bearer scoped-")
        assert OFFLINE_API_KEY not in call["headers"]["authorization"]


def test_a_skipped_step_fails_the_environment_it_belonged_to() -> None:
    partial = Scenario(
        name="handoff-without-slack",
        environments=TRIAGE.environments,
        steps=tuple(step for step in TRIAGE.steps if step.environment_id != "slack"),
        expectations=TRIAGE.expectations,
    )
    with _client(ScriptedArchal()) as client:
        report = run_scenario(client, partial)

    slack = report.scores[1]
    assert not slack.ok
    assert slack.missing == ("/channels/C-onboarding/messages",)
    assert report.restored
    assert not report.ok


def test_a_change_outside_the_task_fails_the_environment() -> None:
    noisy = Scenario(
        name="handoff-plus-noise",
        environments=("slack",),
        steps=(
            TRIAGE.steps[1],
            Step("slack", "Post somewhere nobody asked for", "POST", "/chat.postMessage", {"channel": "C-random", "text": "hello"}),
        ),
        expectations=(
            Expectation(
                "slack",
                must_change=("/channels/C-onboarding/messages",),
                allowed=("/channels/C-onboarding/messages",),
            ),
        ),
    )
    with _client(ScriptedArchal()) as client:
        report = run_scenario(client, noisy)

    slack = report.scores[0]
    assert slack.missing == ()
    assert slack.unexpected == ("/channels/C-random",)
    assert not report.ok


def test_an_untouched_environment_must_stay_untouched() -> None:
    watch_only = Scenario(
        name="handoff-keeping-linear-clean",
        environments=("github", "linear"),
        steps=(TRIAGE.steps[0],),
        expectations=(
            Expectation("github", must_change=("/repos",), allowed=("/repos",)),
            Expectation("linear"),
        ),
    )
    with _client(ScriptedArchal()) as client:
        report = run_scenario(client, watch_only)

    assert [score.ok for score in report.scores] == [True, True]
    assert report.ok


def test_a_rejected_provider_call_is_recorded_not_raised() -> None:
    nameless = Scenario(
        name="handoff-with-a-nameless-repo",
        environments=("github",),
        steps=(Step("github", "Create a repository with no name", "POST", "/user/repos", {"private": True}),),
        expectations=(Expectation("github", must_change=("/repos",), allowed=("/repos",)),),
    )
    with _client(ScriptedArchal()) as client:
        report = run_scenario(client, nameless)

    assert report.calls[0].status_code == 422
    assert not report.calls[0].ok
    assert report.scores[0].missing == ("/repos",)
    assert report.restored
    assert not report.ok


def test_a_reset_that_does_nothing_is_caught() -> None:
    class NoResetArchal(ScriptedArchal):
        """Accepts reset and leaves state alone, like a provider that ignores it."""

        def handle_request(self, request: httpx.Request) -> httpx.Response:
            if request.method == "POST" and request.url.path.endswith("/reset"):
                self.calls.append(_tape(request))
                return httpx.Response(200, json={"status": "ready"})
            return super().handle_request(request)

    with _client(NoResetArchal()) as client:
        report = run_scenario(client)

    assert all(score.ok for score in report.scores)
    assert not report.restored
    assert not report.ok


def test_reset_returns_state_to_the_baseline() -> None:
    script = ScriptedArchal()
    with _client(script) as client:
        assert run_scenario(client).restored
        after = client.get_state("ses_offline", "github").state
    assert after == BASELINE_STATE["github"]


def _tape(request: httpx.Request) -> dict[str, Any]:
    return {
        "method": request.method,
        "url": str(request.url),
        "headers": {key: value for key, value in request.headers.items()},
        "body": request.content.decode() if request.content else "",
    }

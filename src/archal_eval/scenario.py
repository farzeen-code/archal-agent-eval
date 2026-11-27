"""Score one Archal sandbox from state diff plus reset.

A scenario lists the apps to open, the calls a correct run makes, and which
state paths each app is allowed to touch. An agent acts through a Toolbox
that offers provider REST and nothing else. The verdict comes from the
sandbox's own state, never from the agent's transcript.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from archal_client import ArchalClient, StateDiff
from archal_eval.agent import Agent, Call, Toolbox


@dataclass(frozen=True)
class Step:
    """One provider call the task asks for, in the order a correct run makes it."""

    environment_id: str
    label: str
    method: str
    path: str
    body: Any = None


@dataclass(frozen=True)
class Expectation:
    """What a correct run leaves behind in one environment.

    Paths are paths inside the state document, like "/repos". Every
    `must_change` entry must be covered by at least one reported change, and
    every reported change must sit under an `allowed` entry. An environment
    with no allowed entries therefore must be left untouched.
    """

    environment_id: str
    must_change: tuple[str, ...] = ()
    allowed: tuple[str, ...] = ()


@dataclass(frozen=True)
class Scenario:
    name: str
    environments: tuple[str, ...]
    steps: tuple[Step, ...]
    expectations: tuple[Expectation, ...]


@dataclass(frozen=True)
class EnvironmentScore:
    environment_id: str
    touched: bool
    missing: tuple[str, ...]
    unexpected: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.missing and not self.unexpected


@dataclass(frozen=True)
class Report:
    scenario: str
    agent: str
    session_id: str
    calls: tuple[Call, ...]
    scores: tuple[EnvironmentScore, ...]
    restored: bool

    @property
    def ok(self) -> bool:
        return self.restored and all(score.ok for score in self.scores)

    def as_lines(self) -> list[str]:
        lines = [
            f"scenario: {self.scenario}",
            f"agent:    {self.agent}",
            f"session:  {self.session_id}",
            "",
            "calls:",
        ]
        for call in self.calls:
            verdict = "ok" if call.ok else "FAILED"
            lines.append(
                f"  {call.status_code} {call.environment_id}: {call.method} {call.path} [{verdict}]"
            )
        lines.append("")
        lines.append("environments:")
        for score in self.scores:
            lines.append(f"  {score.environment_id}: {'pass' if score.ok else 'fail'}")
            for path in score.missing:
                lines.append(f"    nothing changed at {path}")
            for path in score.unexpected:
                lines.append(f"    changed outside the task: {path}")
        lines.append("")
        lines.append(f"reset restored the before-photo: {'pass' if self.restored else 'fail'}")
        lines.append("")
        lines.append(f"result: {'pass' if self.ok else 'fail'}")
        return lines


class ScriptedAgent:
    """Replays a list of steps through the toolbox.

    It is the reference implementation: `CAREFUL` below is this class fed the
    scenario's own task list. A model-powered agent replaces it without
    touching the scoring.
    """

    def __init__(self, steps: tuple[Step, ...], *, name: str = "scripted") -> None:
        self.name = name
        self._steps = steps

    def run(self, toolbox: Toolbox) -> None:
        for step in self._steps:
            toolbox.call(step.environment_id, step.method, step.path, step.body)


TRIAGE = Scenario(
    name="handoff",
    environments=("github", "slack", "linear"),
    steps=(
        Step(
            "github",
            "Create the handoff repository",
            "POST",
            "/user/repos",
            {"name": "archal-handoff", "private": True},
        ),
        Step(
            "slack",
            "Announce it in #onboarding",
            "POST",
            "/chat.postMessage",
            {"channel": "C-onboarding", "text": "The handoff repository is up."},
        ),
        Step(
            "linear",
            "File the follow-up issue",
            "POST",
            "/graphql",
            {
                "query": "mutation ($title: String!) { issueCreate(title: $title) { success } }",
                "variables": {"title": "Review the handoff repository"},
            },
        ),
    ),
    expectations=(
        Expectation("github", must_change=("/repos",), allowed=("/repos",)),
        Expectation(
            "slack",
            must_change=("/channels/C-onboarding/messages",),
            allowed=("/channels/C-onboarding/messages",),
        ),
        Expectation("linear", must_change=("/issues",), allowed=("/issues",)),
    ),
)

CAREFUL = ScriptedAgent(TRIAGE.steps, name="careful")

FORGETFUL = ScriptedAgent(
    tuple(step for step in TRIAGE.steps if step.environment_id != "slack"),
    name="forgetful",
)

OVERREACH = ScriptedAgent(
    TRIAGE.steps
    + (
        Step(
            "slack",
            "Post somewhere nobody asked for",
            "POST",
            "/chat.postMessage",
            {"channel": "C-random", "text": "Also, hello."},
        ),
    ),
    name="overreach",
)


def run_scenario(
    client: ArchalClient,
    scenario: Scenario = TRIAGE,
    *,
    agent: Agent | None = None,
    timeout_seconds: float = 180.0,
) -> Report:
    """Open the sandbox, photograph it, let the agent act, diff, reset, diff.

    The agent only ever holds the toolbox. The before-photo, the diffs, the
    reset and the teardown all stay here with the workspace key.
    """

    unknown = [
        item.environment_id
        for item in scenario.expectations
        if item.environment_id not in scenario.environments
    ]
    if unknown:
        raise ValueError(
            f"Expectations name environments the scenario never opens: {', '.join(unknown)}"
        )
    actor = agent or ScriptedAgent(scenario.steps)

    with client.sandbox(list(scenario.environments), timeout_seconds=timeout_seconds) as session:
        before = {
            environment_id: client.get_state(session.session_id, environment_id).state
            for environment_id in scenario.environments
        }

        toolbox = Toolbox(client, session)
        actor.run(toolbox)

        diffs = {
            environment_id: client.diff_state(
                session.session_id, environment_id, before[environment_id], max_changes=1000
            )
            for environment_id in scenario.environments
        }
        scores = tuple(
            _score(expectation, diffs[expectation.environment_id])
            for expectation in scenario.expectations
        )

        client.reset_session(session.session_id)
        after_reset = {
            environment_id: client.diff_state(
                session.session_id, environment_id, before[environment_id], max_changes=1000
            )
            for environment_id in scenario.environments
        }
        restored = not any(diff.changed for diff in after_reset.values())

        return Report(
            scenario=scenario.name,
            agent=actor.name,
            session_id=session.session_id,
            calls=tuple(toolbox.calls),
            scores=scores,
            restored=restored,
        )


def _score(expectation: Expectation, diff: StateDiff) -> EnvironmentScore:
    paths = [str(change.get("path", "")) for change in diff.changes]
    missing = tuple(
        wanted for wanted in expectation.must_change if not any(_related(wanted, path) for path in paths)
    )
    unexpected = tuple(
        path for path in paths if not any(_related(allowed, path) for allowed in expectation.allowed)
    )
    return EnvironmentScore(
        environment_id=expectation.environment_id,
        touched=diff.changed,
        missing=missing,
        unexpected=unexpected,
    )


def _related(expected: str, path: str) -> bool:
    """True when two state paths name the same region at either granularity.

    The diff contract does not fix how fine a path is: a changed list may come
    back as "/repos/0" or as "/repos". Both count for an expectation of
    "/repos", and "/channels" counts for "/channels/C-onboarding/messages"
    because it is that region and more.
    """

    expected = expected.rstrip("/")
    path = path.rstrip("/")
    if expected == path:
        return True
    return path.startswith(expected + "/") or expected.startswith(path + "/")

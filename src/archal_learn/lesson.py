"""Interactive lesson. You advance one Archal call at a time.

Offline mode runs the real client against ScriptedArchal. Live mode is the
same sequence against api.archal.ai, and it asks before creating a sandbox.

At every pause: Enter continues, ? explains the step in more detail, q stops.
"""

from __future__ import annotations

import json
import os
from typing import Any

import httpx

from archal_client import ArchalClient, ArchalError
from archal_client.client import DEFAULT_BASE_URL
from archal_learn.script import OFFLINE_API_KEY, ScriptedArchal

LESSON_TTL_SECONDS = 600
TOTAL_STEPS = 8


def main() -> None:
    print("Archal lesson")
    print()
    print("What this is:")
    print("  Archal hands out throwaway copies of real apps (GitHub, Slack,")
    print("  Stripe...), so an agent can act without touching anything real.")
    print("  Each copy is a sandbox. Archal's API calls it a session.")
    print()
    print("  This lesson uses the Python client in src/archal_client to walk")
    print("  one sandbox through eight calls, then checks the two questions")
    print("  an eval asks: did the change happen, and did reset undo it?")
    print()
    print("  1  offline   fake Archal, no account, no charge")
    print("  2  live      one real GitHub sandbox, about $0.10 per minute")
    print("  q  quit")
    print()
    choice = input("Type 1, 2, or q: ").strip().lower()
    if choice in {"q", "quit"}:
        return
    if choice in {"1", "offline"}:
        run_offline()
        return
    if choice in {"2", "live"}:
        run_live()
        return
    print("No lesson selected.")


def run_offline() -> None:
    print()
    print("Offline mode.")
    print("The class below is ArchalClient, the same one a live run uses. Only")
    print("its connection is swapped: ScriptedArchal in src/archal_learn/script.py")
    print("plays Archal's part. The workspace key is a placeholder.")
    print("Watch which requests carry the workspace key and which do not.")
    if not pause(
        "Ready to start",
        "ScriptedArchal is an httpx transport, so the client's code path is\n"
        "identical to a live run. Only the bytes leave differently: nothing\n"
        "goes over the network, and the scripted session becomes ready on the\n"
        "second poll to show why the client has to wait.",
    ):
        return
    script = ScriptedArchal()
    with ArchalClient(OFFLINE_API_KEY, transport=script) as client:
        try:
            _walk(client, script, live=False)
        except ArchalError as exc:
            _report_control_plane(exc)


def run_live() -> None:
    api_key = os.environ.get("ARCHAL_API_KEY", "").strip()
    if not api_key:
        print()
        print("ARCHAL_API_KEY is not set.")
        print("Create a workspace key in the Archal dashboard, then in PowerShell:")
        print('  $env:ARCHAL_API_KEY = "archal_ws_..."')
        print("Do not paste the key into chat. Start the lesson again and choose 2.")
        return
    print()
    print("Live mode spends usage.")
    print("One ready environment costs $0.10 per minute, prorated by the second.")
    print("This run requests only GitHub, with a 10-minute TTL as a backstop.")
    print("Destroy runs before the function returns. Cold start is free, and")
    print("reading the catalog is free. The sandbox is the paid part.")
    print()
    base_url = os.environ.get("ARCHAL_BASE_URL", "").strip() or DEFAULT_BASE_URL
    print(f"API host: {base_url}")
    confirm = input('Type "create" to open the sandbox, or anything else to stop: ').strip()
    if confirm != "create":
        print("No sandbox created.")
        return
    network = RecordingTransport(httpx.HTTPTransport())
    with ArchalClient(api_key, base_url=base_url, transport=network) as client:
        try:
            _walk(client, network, live=True)
        except ArchalError as exc:
            _report_control_plane(exc)


def _walk(client: ArchalClient, tape: Any, *, live: bool) -> None:
    steps = Steps()
    open_id: str | None = None
    try:
        if not steps.show(
            "Ask Archal what apps exist",
            "GET /api/environments asks for the catalog: which apps your account\n"
            "can use. This creates nothing, so no sandbox exists to be billed.",
            "The catalog is per account, so it can differ from a blog post or a\n"
            "hardcoded list. Ask Archal instead of trusting a name list.",
        ):
            return
        catalog = client.list_environments()
        show_exchange(tape, client_key=_key_of(client))
        print("Catalog, shortened:")
        print(_short(catalog))
        say("Your Archal key went to Archal. No sandbox exists yet.")

        startable = startable_ids(catalog)
        print(f"startable now: {len(startable)} ({', '.join(startable) or 'none'})")
        if "github" not in startable:
            print()
            print("Archal is not admitting github right now, so step 2 would fail.")
            print("Nothing was created and nothing was billed. Try again later.")
            return

        if not steps.show(
            "Start a sandbox with GitHub in it",
            "POST /api/sessions asks for one sandbox containing GitHub.\n"
            "Archal answers as soon as it accepts the request, so the answer may\n"
            "still say 'starting' and have no address yet. That is normal.",
            "Idempotency-Key is a name for this create. If the network drops and\n"
            "the client retries with the same key and body, Archal returns the\n"
            "same sandbox instead of starting a second billable one. The same key\n"
            "with a different body is rejected (409), so a retry cannot change\n"
            "what was created.",
        ):
            return
        try:
            created = client.create_session(["github"], ttl_seconds=LESSON_TTL_SECONDS)
        except ArchalError as exc:
            _report_control_plane(exc)
            return
        open_id = created.session_id
        show_exchange(tape, client_key=_key_of(client))
        print(f"sessionId={created.session_id} status={created.status}")
        print(f"idempotency key={created.idempotency_key}")
        github = created.environments.get("github")
        if github is not None:
            print(f"github status={github.status} apiBaseUrl={github.api_base_url}")
        say("A sandbox exists now. Billing starts when GitHub inside it is ready.")

        if not steps.show(
            "Wait until GitHub inside is ready",
            "GET /api/sessions/{id} asks 'ready yet?' until the sandbox is ready\n"
            "and GitHub itself is ready. Ready means two things are present:\n"
            "a web address to call, and short-lived keys to call it with.",
            "There are two levels of ready. The session has a status (ready or\n"
            "running), and each app inside has its own status, URL and keys. The\n"
            "client requires both, because a session can say ready while one app\n"
            "inside it is still dead.",
        ):
            return
        try:
            ready = client.wait_until_ready(created.session_id)
        except ArchalError as exc:
            _report_control_plane(exc)
            return
        show_exchange(tape, client_key=_key_of(client))
        connection = ready.connection("github")
        print(f"status={ready.status} github={connection.status}")
        print(f"apiBaseUrl={connection.api_base_url}")
        print("credential header names: " + ", ".join(connection.headers))
        print("credential values stay hidden. They expire with the sandbox.")
        say("Two different keys exist now: yours opens Archal, this one opens\n"
            "     the fake GitHub. Keep them apart.")

        if not steps.show(
            "Call GitHub the way an agent would",
            "GET {apiBaseUrl}/user asks GitHub who the sandbox is logged in as.\n"
            "The client copies the sandbox's own keys and deliberately does not\n"
            "attach your Archal key.",
            "A provider error (GitHub says 422, Slack says 404) comes back as an\n"
            "ordinary response, not an exception, so an eval can record what\n"
            "happened instead of crashing. The client also refuses to put your\n"
            "Archal key on a sandbox request, and refuses paths that climb out of\n"
            "the app, like /user/../admin.",
        ):
            return
        user = client.call_environment(ready, "github", "GET", "/user")
        show_exchange(tape, client_key=_key_of(client))
        print(f"provider status={user.status_code}")
        print(_short(user.body))
        say("That request carried only the sandbox's key. Yours stayed home.")

        if not steps.show(
            "Photograph the sandbox before changing it",
            "GET .../state returns the whole contents of GitHub inside this\n"
            "sandbox. The reply is an envelope: ids, a format name, and a field\n"
            "called state. Only state is the actual content.",
            "Archal does not remember this picture for you. You hold it, then hand\n"
            "it back when you ask for a diff. That is why the client returns the\n"
            "whole envelope but the diff call is given only the inner state.",
        ):
            return
        before = client.get_state(ready.session_id, "github")
        show_exchange(tape, client_key=_key_of(client))
        print(f"schema={before.schema} environment={before.environment_id}")
        print("Inner state, shortened:")
        print(_short(before.state))
        say("This picture is your 'before'. Everything after is compared to it.")

        if not steps.show(
            "Change something, then diff",
            "POST /user/repos creates a repository, a normal GitHub write.\n"
            "Then POST .../state/diff compares the sandbox now with your photo.",
            "The diff is the scoring hook. It reports which paths changed and how\n"
            "many. A judge can read it; the agent cannot fake it, because it is\n"
            "computed from the sandbox's real contents.",
        ):
            return
        if live:
            go = input('Type "mutate" to create a repo, or press Enter to skip: ').strip()
        else:
            go = "mutate" if pause("Run the write") else ""
            if go == "":
                return
        diff = None
        if go == "mutate":
            created_repo = client.call_environment(
                ready,
                "github",
                "POST",
                "/user/repos",
                json_body={"name": "archal-learn-demo", "private": True},
            )
            show_exchange(tape, client_key=_key_of(client))
            print(f"provider status={created_repo.status_code}")
            print(_short(created_repo.body))
            try:
                diff = client.diff_state(ready.session_id, "github", before.state)
            except ArchalError as exc:
                _report_control_plane(exc)
            else:
                show_exchange(tape, client_key=_key_of(client))
                _print_diff(diff)
        else:
            print("Skipped the write. A diff with no write should report changed false.")
        say("'changed' answers: did the agent's action actually land in content?")

        if not steps.show(
            "Reset, then diff again to score the restore",
            "POST /api/sessions/{id}/reset puts the sandbox back on the contents\n"
            "it had when it was created. Then the same photo is compared again.\n"
            "If the reset worked, the answer should be 'no changes'.",
            "This gives two passes from one run. First: the write was visible in\n"
            "state. Second: reset returned the sandbox to the exact before-photo.\n"
            "That is an eval in miniature. Grow it by adding apps and asking\n"
            "'did the right thing change, and only the right thing?'",
        ):
            return
        try:
            client.reset_session(ready.session_id)
            show_exchange(tape, client_key=_key_of(client))
            restored = client.diff_state(ready.session_id, "github", before.state)
        except ArchalError as exc:
            _report_control_plane(exc)
            return
        show_exchange(tape, client_key=_key_of(client))
        _print_diff(restored)
        wrote = diff.changed if diff is not None else None
        print()
        print("Score")
        if wrote is None:
            print("  the write showed up in state:     skipped")
        else:
            print(f"  the write showed up in state:     {'pass' if wrote else 'fail'}")
        print(f"  reset restored the before-photo:  {'pass' if not restored.changed else 'fail'}")

        if not steps.show(
            "Destroy the sandbox",
            "DELETE /api/sessions/{id} is the normal end of a run. The TTL is a\n"
            "safety net for a crashed lesson, not the cleanup path you rely on.",
            "Destroy also runs when an earlier step fails, you press q, or the\n"
            "script is interrupted: the finally block below always tears down.\n"
            "In CI the same rule becomes an always-run step, because a leaked\n"
            "sandbox keeps billing.",
        ):
            return
        _destroy(client, open_id, tape)
        open_id = None

        print()
        print("Done. One run, eight calls.")
        print("  catalog -> create -> wait -> call -> snapshot -> diff -> reset -> destroy")
        print()
        print("What you now have: a Python client that speaks Archal's lifecycle, and")
        print("a scoring pattern that uses only state diff plus reset.")
        print("Next when you want it: a second app in the same sandbox (Slack or")
        print("Linear), then an agent that makes the writes itself, then CI.")
    finally:
        if open_id is not None:
            _destroy(client, open_id, tape)

def startable_ids(catalog: dict[str, Any]) -> list[str]:
    """Ids of environments Archal says can boot right now."""

    entries = catalog.get("environments")
    if not isinstance(entries, list):
        return []
    return [
        str(entry["id"])
        for entry in entries
        if isinstance(entry, dict) and entry.get("id") and entry.get("startable")
    ]


class Steps:
    """Numbers the steps and shows each one before its call runs."""

    def __init__(self) -> None:
        self.number = 0

    def show(self, title: str, plain: str, detail: str | None = None) -> bool:
        self.number += 1
        print()
        print(f"=== Step {self.number} of {TOTAL_STEPS} - {title} ===")
        print(plain)
        return pause("Run this step", detail)


def say(text: str) -> None:
    print()
    print(f"Meaning: {text}")


def pause(prompt: str = "Continue", detail: str | None = None) -> bool:
    while True:
        try:
            answer = input(f"{prompt} [Enter = go, ? = more, q = quit]: ").strip().lower()
        except EOFError:
            print()
            return False
        if answer in {"q", "quit"}:
            return False
        if answer == "?":
            print(detail or "No extra detail for this step.")
            continue
        return True


def _destroy(client: ArchalClient, session_id: str, tape: Any) -> None:
    try:
        client.destroy_session(session_id)
    except ArchalError as exc:
        _report_control_plane(exc)
        return
    show_exchange(tape, client_key=_key_of(client))
    print(f"destroyed {session_id}")


def _print_diff(diff: Any) -> None:
    print(
        f"changed={diff.changed} totalChanges={diff.total_changes} "
        f"truncated={diff.truncated}"
    )
    for change in diff.changes[:8]:
        print(f"  {change.get('op')} {change.get('path')}")
    if len(diff.changes) > 8:
        print(f"  ... {len(diff.changes) - 8} more")


def show_exchange(tape: Any, *, client_key: str) -> None:
    call = tape.calls[-1]
    print()
    print(f"Request just made: {call['method']} {call['url']}")
    for name, value in call["headers"].items():
        if name.lower() in {"host", "content-length", "accept", "accept-encoding", "connection", "user-agent"}:
            continue
        shown = "<redacted>" if _secret(value, client_key) else value
        print(f"   {name}: {shown}")
    body = call.get("body") or ""
    if body:
        print("   body: " + _short(_loads(body)))


def _secret(value: str, client_key: str) -> bool:
    return client_key in value or "token" in value.lower() or value.lower().startswith("bearer ")


def _loads(body: str) -> Any:
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        return body


def _short(value: Any, limit: int = 700) -> str:
    text = json.dumps(value, indent=2, default=str) if not isinstance(value, str) else value
    if len(text) <= limit:
        return text
    return text[:limit] + "\n... truncated ..."


def _report_control_plane(exc: ArchalError) -> None:
    print(f"Control plane error: {exc}")
    if exc.request_id:
        print(f"request id: {exc.request_id}")


def _key_of(client: ArchalClient) -> str:
    return client._api_key


class RecordingTransport(httpx.BaseTransport):
    """Copies each request so the lesson can show it, then forwards to the network."""

    def __init__(self, inner: httpx.BaseTransport) -> None:
        self.inner = inner
        self.calls: list[dict[str, Any]] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(
            {
                "method": request.method,
                "url": str(request.url),
                "headers": {key: value for key, value in request.headers.items()},
                "body": request.content.decode() if request.content else "",
            }
        )
        return self.inner.handle_request(request)

    def close(self) -> None:
        self.inner.close()

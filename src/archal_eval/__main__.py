"""Run the scenario offline, or against one live sandbox.

    python -m archal_eval           offline, free: checks the scorer itself
    python -m archal_eval --live    live, billable, needs ARCHAL_API_KEY
"""

from __future__ import annotations

import os
import sys

from archal_client import ArchalClient, ArchalError
from archal_client.client import DEFAULT_BASE_URL
from archal_eval.scenario import CAREFUL, FORGETFUL, OVERREACH, TRIAGE, Report, run_scenario
from archal_learn.lesson import startable_ids
from archal_learn.script import OFFLINE_API_KEY, ScriptedArchal

DEMO = ((CAREFUL, True), (FORGETFUL, False), (OVERREACH, False))


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if "--live" in arguments:
        report = run_live()
        if report is None:
            return 2
        print()
        print("\n".join(report.as_lines()))
        return 0 if report.ok else 1
    return run_offline()


def run_offline() -> int:
    print("Offline: the real client and the real scorer, ScriptedArchal in")
    print("place of Archal. Three agents, three verdicts, nothing billed.")
    matched = True
    script = ScriptedArchal()
    with ArchalClient(OFFLINE_API_KEY, transport=script, sleeper=lambda seconds: None) as client:
        for agent, expected in DEMO:
            try:
                report = run_scenario(client, agent=agent)
            except ArchalError as exc:
                _report_control_plane(exc)
                return 2
            print()
            print("\n".join(report.as_lines()))
            matched = matched and report.ok == expected
    print()
    print(f"scorer self-check: {'pass' if matched else 'fail'}")
    print("  a correct agent passes; a forgetful one and an overreaching one do not.")
    return 0 if matched else 1


def run_live() -> Report | None:
    api_key = os.environ.get("ARCHAL_API_KEY", "").strip()
    if not api_key:
        print("ARCHAL_API_KEY is not set.")
        print("Create a workspace key in the Archal dashboard, then in PowerShell:")
        print('  $env:ARCHAL_API_KEY = "archal_ws_..."')
        print("Do not paste the key into chat.")
        return None

    base_url = os.environ.get("ARCHAL_BASE_URL", "").strip() or DEFAULT_BASE_URL
    print(f"API host: {base_url}")
    print()
    print("Live mode spends usage.")
    print("Three ready environments cost about $0.30 per minute, prorated by the")
    print("second. Reading the catalog is free. Destroy runs before this returns.")
    print("This run scores the reference agent. Put a real agent where CAREFUL is.")
    print()
    confirm = input('Type "run" to create the sandbox, or anything else to stop: ').strip()
    if confirm != "run":
        print("No sandbox created.")
        return None

    with ArchalClient(api_key, base_url=base_url) as client:
        try:
            startable = startable_ids(client.list_environments())
            blocked = [
                environment_id
                for environment_id in TRIAGE.environments
                if environment_id not in startable
            ]
            if blocked:
                print(f"Not startable right now: {', '.join(blocked)}.")
                print("Nothing was created and nothing was billed. Try again later.")
                return None
            return run_scenario(client, agent=CAREFUL)
        except ArchalError as exc:
            _report_control_plane(exc)
            return None


def _report_control_plane(exc: ArchalError) -> None:
    print(f"Control plane error: {exc}")
    if exc.request_id:
        print(f"request id: {exc.request_id}")


if __name__ == "__main__":
    raise SystemExit(main())

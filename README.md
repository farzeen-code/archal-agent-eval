# archal-agent-eval

A Python client for Archal's sandbox lifecycle, a step-through lesson built on it,
and an eval that scores an agent from what changed inside the sandbox — never from
what the agent says it did.

Archal hands out throwaway copies of real apps (GitHub, Slack, Linear, and others)
so an agent can act without touching anything real. This repo answers two questions
about such a run, using Archal's own state diff plus reset:

1. Did the right thing change, and only the right thing?
2. Did reset return the sandbox to the state it had before the run?

## Status

| | |
|---|---|
| Offline | Complete. 26 tests, no network, no account, $0. |
| Live | Never run. `api.archal.ai` has served a TLS certificate that expired 2026-10-25; re-checked 2026-11-27. No sandbox has ever been created by this code. |
| Spend | $0.00. Every run so far stopped at the free catalog read or ran against the in-process fake. |

The client's wire behavior is aligned to the published `archal@0.11.3` TypeScript
package, not to blog posts: `reset` sends `{}`, `destroy` carries its own
`Idempotency-Key`, ids are URL-escaped, and "ready" requires both the session status
and every environment's URL plus scoped headers.

## Three programs

| Entry point | What it does | Cost |
|---|---|---|
| `python -m archal_learn` | Interactive lesson. Eight Archal calls, one at a time, with a plain-English explanation before each. `?` at any pause for detail, `q` to stop (the sandbox is still destroyed). | free offline, ~$0.10/min live |
| `python -m archal_eval` | Runs the GitHub + Slack + Linear scenario against three reference agents and checks that the scorer discriminates: the correct one passes, the forgetful and overreaching ones fail. | free offline |
| `python -m archal_eval --live` | Same scenario against one real sandbox. Prints the host and cost, requires you to type `run`, and aborts before creating anything if an environment is not startable. | ~$0.30/min for three environments |

<img src="assets/lesson.png" width="700" alt="archal_learn showing Step 3 polling and two-key isolation">

## What a run does

1. Open one sandbox containing GitHub, Slack and Linear.
2. Photograph each app's state (`GET .../state`) — the before-image Archal does not
   keep for you.
3. Hand the agent a `Toolbox`: provider REST and nothing else. No state, no diff,
   no reset, no destroy. The workspace key never enters this object.
4. The agent acts. Every call is recorded as it goes over the wire.
5. Diff each app against the before-photo (`POST .../state/diff`).
6. Score: required paths must change, nothing outside the allowed paths may change.
7. Reset, then diff again. Empty means the reset restored the before-photo.
8. Destroy. Runs on every exit path, including exceptions and interrupts.

The scorer is checked by its rejects: `FORGETFUL` (drops the Slack step) and
`OVERREACH` (posts to an unasked-for channel) must fail, or the program exits
non-zero. A scorer that passes everything measures nothing.

## Measured vs derived

| Claim | Basis |
|---|---|
| Client request shapes match `archal@0.11.3` | Measured: read from the published package; pinned by tests |
| Scorer separates correct, forgetful and overreaching agents | Measured: `tests/test_agent.py`, offline |
| The workspace key never reaches a sandbox URL | Measured: enforced by the client and asserted over every recorded request |
| Reset restores the declared baseline | Measured offline against the fake; unverified live |
| Diff path granularity (`/repos` vs `/repos/0`) | Derived: the contract does not fix it, so scoring matches by prefix in both directions |
| `api.archal.ai` broken, `archal.ai` proxies the lifecycle routes | Measured: certificate dates; unauthenticated probes return 401 on `archal.ai` |
| Admission / startability | Derived from an earlier catalog read that showed no startable environments; not re-checked |

## Design rules

- **Two keys, never mixed.** The workspace key opens Archal. Each app gets a
  short-lived provider credential. The client refuses to attach the workspace key
  to a sandbox request, refuses caller headers that try, and refuses paths that
  climb out of the app.
- **The judge is outside the agent.** The agent holds a `Toolbox` with one verb.
  State, diff, reset and teardown live in the runner, which is the only code
  holding the workspace key.
- **Fakes speak the real paths.** `ScriptedArchal` is an `httpx` transport, so the
  client's code path offline is identical to live; only the bytes stay in-process.
- **Provider errors are data.** A 4xx from an app is recorded and scored, not
  raised, so a failed action fails the run instead of crashing it.

## Layout

```
src/archal_client/   client.py models.py errors.py   lifecycle calls, typed results
src/archal_learn/    lesson.py script.py             interactive lesson + in-process fake
src/archal_eval/     scenario.py agent.py __main__.py scenario, toolbox, scoring, CLI
tests/               test_client.py test_lesson.py test_scenario.py test_agent.py
```

## Usage

```bash
python -m venv .venv
.venv\Scripts\pip install -e ".[dev]"

.venv\Scripts\python -m pytest -q
.venv\Scripts\python -m archal_learn
.venv\Scripts\python -m archal_eval
```

Live, once the host is reachable and the environments are startable:

```powershell
$env:ARCHAL_API_KEY = "archal_ws_..."
.venv\Scripts\python -m archal_eval --live
```

`ARCHAL_BASE_URL` overrides the host when the documented one is unusable.

## Known limits

- No live run has happened, so real diff granularity and reset semantics for
  seeded samples are assumptions, not observations.
- The three reference agents replay fixed step lists; they are the harness's own
  control group, not models. A model agent only needs `name` and
  `run(toolbox)` — scoring is unchanged.
- The `Toolbox` is a Python-level boundary, not process isolation. Anything
  untrusted belongs in its own process with its own network rules.
- One scenario, three apps. The shape supports more; nothing else has been tried.
- No CI scaffold. Archal's own docs state that no verified workflow exists yet;
  this repo deliberately stops at a locally runnable check.
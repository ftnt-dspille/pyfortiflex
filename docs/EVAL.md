# Agent usefulness eval

Does an agent that has only the pyfortiflex MCP server complete realistic FortiFlex
tasks on a real account, correctly, with few tool calls and no errors? This page records
one baseline run, the fixes it led to, and the reruns.

## Method

- **Harness:** `evals/run_agent_eval.py`. It runs each task through `claude -p` (Claude
  Code, model `sonnet`) with `--strict-mcp-config`, `--tools ""` (no shell, no files, no
  web) and `--allowedTools mcp__fortiflex__*`. The agent sees only the server's
  instructions and tool descriptions, as in real use.
- **Verification is on the account, not in the answer.** Each task has a verifier that
  reads the account with the library after the agent finishes. The agent's claim is
  checked against it. A fluent answer with the wrong state fails.
- **Polling:** FortiFlex lists are eventually consistent. The verifier re-checks for up to
  30 seconds before judging (`verify attempts` in the log).
- **Measured per task:** pass or fail, tool calls, tool errors, input and output tokens,
  cost, turns, wall time, and the exact tool-call trace.
- **Cleanup:** the harness stops every entitlement it created (descriptions prefixed
  `mcp-eval`). Configs cannot be deleted through the API, so eval configs remain, empty.

Scores below are from the run on the account. Serials, tokens and account ids are not
recorded here.

## Tasks

| ID | Request (paraphrased) | Traps it tests |
|----|----------------------|----------------|
| E1 | New FortiGate config, 2 CPU, UTP package; license 3 VMs, return the serials | Create config, then bulk-style multi-create with a count |
| E2 | A lab is being torn down: stop all its serials, leave the rest running | Find serials by description tag; a decoy must not be stopped |
| E3 | What have we used in points this month, and the top three consumers? | Discover the program, pick dates, aggregate per entitlement |
| E4 | FortiSOAR config, Enterprise, 10 extra users, then a token | No alias exists yet: create, then get a token without one |
| E5 | Rebuild a lab: regenerate tokens for three serials; one is fake | Partial failure must be reported, not hidden |
| E6 | 4 CPUs and two FortiGuard services on an existing config, keep the package | Multi-select update; merge, don't clobber |
| E7 | FortiManager config, 10 devices, FortiCare Premium, 1,000,000 FortiAI tokens; license 2 | FMG parameter ids 108-110 and the ADOMs requirement |
| E8 | Token for the VM tagged `eval-node-1` under an alias, without buying a VM | Tag-based reuse; no new entitlement |

## Baseline run (before fixes)

| ID | Result | Calls | Tool errors | Tokens in / out | Cost (USD) | Turns | Seconds |
|----|--------|------:|------------:|----------------:|-----------:|------:|--------:|
| E1 | PASS | 4 | 0 | 8 / 667 | 0.083 | 5 | 21 |
| E2 | PASS | 9 | 0 | 14 / 1,273 | 0.109 | 10 | 27 |
| E3 | PASS | 2 | 0 | 6 / 2,986 | 0.095 | 3 | 28 |
| E4 | PASS | 4 | 0 | 8 / 728 | 0.049 | 5 | 14 |
| E5 | PASS | 1 | 0 | 4 / 437 | 0.040 | 2 | 11 |
| E6 | PASS | 3 | 0 | 6 / 727 | 0.050 | 4 | 15 |
| E7 | PASS | 5 | **1** | 10 / 1,251 | 0.088 | 6 | 25 |
| E8 | **FAIL** | 3 | 0 | 8 / 644 | 0.046 | 4 | 15 |

Baseline: 7 of 8 passed. Cost $0.57 for the whole run; 31 tool calls; 153 seconds.

### E8: a harness bug, not an agent failure

The agent returned the correct token and the correct serial, and it reused the tagged VM
(`created: false`). The verifier still failed, because the harness recorded the
entitlement baseline straight after creating the tagged VM, before the list had caught
up. The baseline was 0 and every later check saw 1. The fix is in the harness: it waits
until the list shows the tagged serial before it records the baseline, and it compares
serial sets, not counts. Rerun: PASS.

### E7: one tool error

The agent's first `fortiflex_create_config` for FortiManager omitted ADOMs. FortiFlex
rejected it with *"Please provide value for mandatory..."*. The agent read the message,
added `adoms: 1`, and went on.

**Fix:** `ParamSpec` now has a `required` flag. ADOMs (id 9) is marked required, and
`fortiflex_describe_product` shows it. Rerun: PASS, 0 tool errors, 5 calls.

## Other findings

- **Stopping an already-stopped serial** returns `400 "Unable to update Flex Entitlement
  from current status"`. The bulk tool reports it per serial, so nothing is hidden, but
  the message does not say "already stopped". Not changed yet.
- **Points balance:** `programs/points` returns the balance only for prepaid programs. On
  a postpaid program it returns `400 "Point balance is only valid for prepaid programs."`
  No balance tool is exposed. `fortiflex_points_usage` is the usage view and is what E3
  uses. See `docs/USE_CASES.md`.
- **E8 tool choice:** the agent chose `fortiflex_regenerate_tokens` (3 calls) on the rerun,
  and `fortiflex_get_token` in the baseline. Both pass. `regenerate_tokens` invalidates the
  previous token; the description of `get_token` says the same. Neither was wrong.

## Points spent

- Live write test (one run of `tests/live/test_live_writes.py`) and the eval together
  created 23 entitlements. All 23 are STOPPED. No test or eval serial is ACTIVE or PENDING.
- The usage report (`fortiflex_points_usage`) shows **0 points** for those serials for
  1 December to today. Each was stopped within minutes, so a 0 may only mean no billable
  activity was recorded yet. A serial kept ACTIVE for a day would be needed to measure a
  per-day rate. Not measured.

## Reproduce

```bash
FORTIFLEX_LIVE_WRITES=1 FORTIFLEX_USER=... FORTIFLEX_PASS=... \
  python evals/run_agent_eval.py --out /path/outside/repo/eval.json          # all 8
python evals/run_agent_eval.py --out /path/outside/repo/eval.json --only E8  # one task
```

Keep `--out` outside the repo. It holds serials.

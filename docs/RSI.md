# RSI runtime: bounded autonomous improvement of workflow skills

This is an executable candidate, not a claim that the production workflow or the live platform has been deployed. The protected control plane and its evaluation contracts must not be modified by candidate agents.

## Runtime architecture

- Observe: `run` consumes the active bundle, evaluates a task against operator-authored criteria without revealing the expected answer to its solver, persists both pass/fail regression cases, and queues failures. `ingest` accepts externally verified, redacted corrections from the existing workflow.
- Improve: `step`/ `watch` reproduces the target failure, asks a separate proposer for a minimal revision, and retries rejected candidates within a fixed budget. All incident states, frozen candidates, results and references live in SQLite.
- Evaluate: baseline, candidate, and confirmation evaluations use the same frozen criteria. A candidate must pass its target, preserve all baseline passes, and receive a separate reviewer approval bound to its digest. A candidate is not allowed to update its evaluator, tests, policy, credentials, executable code, or production repository.
- Promote: the active version pointer switches atomically in the local SQLite database. The next `run` consumes the new bundle. `rollback` switches to the recorded parent. `verify` rechecks previously confirmed results, repeats observed failures, and automatically switches back to the parent only when it demonstrably restores the lost cases without sacrificing currently passing cases; it also queues confirmed regressions. This is not a GitHub merge, a published note, or a modification of the installed production Skill.
- Operational boundary: a new task with no trustworthy expected behavior cannot be declared a regression automatically. Use verified user feedback or a deterministic check. Platform capabilities still require real logged-in read-only evidence. Code/schema/control-plane changes require a separate branch and full independent verification.

## Preflight (required before starting unattended use)

1. Check out this PR branch in a local workspace. Python 3.10+ and a working, authenticated Codex CLI are required for the included adapter.
2. Run the complete test suite in docs/DEVELOPMENT.md.
3. Use a dedicated OS account or isolated runtime with only redacted task inputs, no production credentials, no write-capable MCP/plugins, no private workspace, no inherited personal instructions or accessible holdout/test files. Read-only CLI sandbox alone is NOT proof of these properties. Review actual system and user config, model access, cost controls and data processing approval. A fresh temporary working directory is not a complete security boundary.
4. Configure three trusted adapter commands (different roles; independent reviewer context/identity verified by operator). Distinct command lines alone do not prove reviewer independence. Where required, configure a distinct reviewer model. The included adapter uses separate non-resumed read-only Codex exec invocations, structured outputs, and local evidence. It has not been exercised against a real Codex service here.
5. Keep the SQLite DB, policy, evidence directory and adapter scripts outside the editable candidate bundle. Create the state directory with restrictive permissions. Keep actual user data, identifiers, and raw transcripts outside the public repository.

## Setup example (run only after preflight)

From the checked-out repository root:

```bash
umask 077
mkdir -p "$HOME/.local/share/xhs-rsi/evidence"
python3 - <<'PY'
import json, sys
from pathlib import Path
root = Path.cwd()
state = Path.home()/".local/share/xhs-rsi"
adapter = root/"skills/xhs-workflow/scripts/codex_rsi_adapter.py"
paths = ["skills/xhs-content-review/SKILL.md", "skills/xhs-content-review/references/data-analysis.md", "skills/xhs-iterate/SKILL.md"]
fixed_paths = ["skills/xhs-workflow/SKILL.md", "skills/xhs-workflow/references/runtime-capabilities.md", "skills/xhs-workflow/references/hitl-gates.md", "skills/xhs-workflow/references/coverage-and-rsi.md"]
policy = {"allowed_paths": paths, "fixed_context": {p:(root/p).read_text() for p in fixed_paths}, "max_attempts": 3, "timeout": 600}
for key, role in [("proposer","propose"),("evaluator","evaluate"),("reviewer","review")]:
    policy[key] = [sys.executable,str(adapter),role,"--evidence-dir",str(state/"evidence"),"--timeout","120"]
(state/"policy.json").write_text(json.dumps(policy),encoding="utf-8")
(state/"seed.json").write_text(json.dumps({p:(root/p).read_text() for p in paths}),encoding="utf-8")
PY
RSI="$PWD/skills/xhs-workflow/scripts/rsi_controller.py"
S="$HOME/.local/share/xhs-rsi"
python3 "$RSI" --state "$S/state.db" --policy "$S/policy.json" init --input "$S/seed.json"
```

The setup is an example, not an unattended authorization. Replace adapter paths or model settings as needed before initializing. Policy is pinned by digest at initialization. An operator-controlled migration is required for policy changes.

## Run and observe

Use a case with stable ID, redacted input, independently determined expected behavior and a local evidence reference. Import the array of seed cases one at a time (each case is one JSON object); the sample cases are synthetic, not live account observations. Example cases are in `skills/xhs-workflow/references/rsi-regression-cases.json`. The supplied adapter performs text-task simulations and grading; it does not collect live platform data.

```bash
python3 "$RSI" --state "$S/state.db" --policy "$S/policy.json" run --input /path/to/redacted-case.json
python3 "$RSI" --state "$S/state.db" --policy "$S/policy.json" ingest --input /path/to/verified-correction.json
python3 "$RSI" --state "$S/state.db" --policy "$S/policy.json" step
python3 "$RSI" --state "$S/state.db" --policy "$S/policy.json" status
python3 "$RSI" --state "$S/state.db" --policy "$S/policy.json" export
python3 "$RSI" --state "$S/state.db" --policy "$S/policy.json" verify
python3 "$RSI" --state "$S/state.db" --policy "$S/policy.json" rollback
```

Start the worker on the dedicated runtime with `watch --interval 60 --verify-every 60` only after validating the real adapters and explicitly authorizing costs and data processing. The verify interval counts worker ticks, not elapsed minutes; omit `--verify-every` to disable periodic health checks. The operator owns the service lifecycle. Stop the process to stop polling. A run that exceeds the retry budget is blocked and remains in the incident/regression database; it is not marked repaired. Existing production workflow use is not automatically intercepted: wire the verified-feedback hook to `ingest` and use `run` for scoped read-only tasks.

## Limitations / remaining production gates

- The local active-bundle pointer is consumed by this runtime, not by arbitrary existing Codex chats. Full integration into the already-installed workflow, live PC/App inventory, actual model evals, independent review and deployment are not yet verified.
- SQLite serializes candidate transactions. A crash during an in-flight transaction rolls back it; retry costs may recur. There is no external service supervisor or cross-host exactly-once delivery.
- Semantic model evaluations are fallible and stochastic. Passing synthetic tests does not prove user-facing correctness, live platform data completeness, or guaranteed monotonically improving performance. Treat model-generated candidates as untrusted. Do not let a candidate write the controller, evaluation criteria, policy, auth, executable code or publishing gates.
- Evaluation cost increases with the corpus; the adapter timeout fails closed. Plan a capped budget, held-out evaluation and an independently approved corpus migration before scaling.
- The current automatic mutation scope is explicitly allowed non-executable Markdown only. Broader executable changes require sandboxed code tests and separately approved production integration; they are not silently enabled.

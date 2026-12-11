# PerfPilot Agent Guide

This file defines how coding agents should work in this repository. The repository is currently being initialized, so follow established project conventions as they appear and update this guide when the stack or architecture becomes stable.

## Start every task with context

- Read the user request, this file, the root manifest, and the nearest relevant source and test files before editing.
- Translate the request into a concrete outcome and identify how completion will be verified.
- Ask a question only when the missing answer would materially change behavior, architecture, data, or external side effects. Otherwise, make the smallest reasonable assumption and state it.
- Preserve user-authored and unrelated changes. Never clean or rewrite unrelated files.

## Scope and implementation

- Make the smallest coherent change that fully solves the requested problem.
- Follow existing names, patterns, dependencies, and directory boundaries before introducing new ones.
- Do not combine feature work with unrelated refactoring.
- Do not add packages, services, infrastructure, or new architectural layers without a concrete need.
- Treat security, accessibility, input validation, error states, and loading states as part of the feature when they affect real users.
- Use the local `perfpilot-project-guidelines` skill for scaffolding, new modules, directory changes, dependency decisions, or architectural work.

## Intended repository shape

Until the chosen framework establishes stronger conventions, prefer this minimal shape:

```text
src/                  Product code
  features/           Feature-owned UI, logic, services, and tests
  shared/             Proven reusable primitives and infrastructure
public/               Static assets, when applicable
tests/                Cross-feature or end-to-end tests only
docs/                 Architecture or operating notes that remain useful
```

Do not create empty directories. Adapt this layout to framework requirements rather than fighting the framework.

## Quality checks

- Add or update focused tests for changed behavior when a test framework exists.
- Run the closest relevant test first.
- Before handoff, run applicable repository scripts for tests, linting, type checking, and builds.
- If a check cannot run, report the exact reason instead of claiming success.
- Avoid broad formatting or generated-file changes unrelated to the task.

## Completion report

State what changed, where it changed, which checks passed, and any meaningful remaining risk or follow-up. Keep the report concise and evidence-based.

## Established stack and documentation

- Python 3.12, uv, Pydantic v2, Docker Python SDK, pytest/pytest-asyncio.
- Product package: `src/perfpilot`; tests: `tests/unit` and `tests/integration`.
- Run `uv run pytest tests/unit -q`, the available Docker tests documented in README,
  `uv run ruff check .`, `uv run mypy src`, and `uv build` before handoff.
- Keep the approved roadmap in `docs/roadmap.md`; milestone decisions, progress, evidence,
  and limitations belong in the matching file under `docs/milestones/` (M1–M17).
- Never expose benchmark reference patches or Git history to workload interfaces.
- Preserve original and prepared images. Start a new milestone only after operator review of the previous one.

- M2 operator APIs live in `benchmarking`; sanitized task loading lives in `adapters`.
  Never expose trusted bundle installation, report retrieval, policy or cache mutation
  as unrestricted agent tools. Keep benchmark measurements serialized.

- Baseline-only profiling lives in `profiling`; its container runner and analysis
  module must stay standard-library-only and Python 3.10 compatible. Keep profile
  evidence diagnostic and separate from M2 measurements, caches and verdicts.

- M4 operator APIs live in `retrieval`; source export uses the existing trusted-report
  boundary. SIE transmission requires exact operator-approved public document/query hashes.
  Never expose source-export, report, billing or evaluation capabilities as unrestricted tools.
- Keep the cumulative SIE inference ledger in one SQLite store (ceilings $20, 500 M tokens,
  10,000 requests, defined once in `schemas/retrieval.py`), retain ambiguous
  reservations and resume completed batches. Never publish incomplete dense indexes.
- Retrieval CPU/container work uses the measurement lease; release it during API waits.
  Frozen evaluation labels are operator-only and must not enter investigation contexts.
- M5–M7 uses one bounded LangGraph workflow and two logical model roles. Keep all
  candidate verdicts in M2 and require fresh verification before reporting success.
  Live model/SIE source transmission needs a concrete provider-specific operator
  authorization manifest. Gemini remains the default; OpenAI is an explicit option.
  Keep all LLM reservations in the same cumulative ledger. Never apply a candidate
  patch to the host repository without separate approval.
- M8–M9 operator evaluation lives in `evaluation`; keep its real-task outcome denominator explicit. Trusted workload setup is outside timed M2 callable execution and outside M3 profiling. Baseline preflight precedes candidate generation. Preserve the successful 26063 evidence and all existing reservations. New image preparation and source transmission require concrete manifests; do not expose retained solutions to new agent contexts.
- M11 presentation lives in `src/perfpilot/api` and `frontend`. The API serves a validated, Git-ignored historical bundle and binds to localhost; ordinary dashboard usage and playback must not invoke providers, Docker or patch application. Keep host verdicts authoritative and label model findings, initial measurements and historical evidence accurately.
- M13 CLI lives in `src/perfpilot/cli` (entry point `perfpilot`). Keep it a thin wrapper: decisions stay in the engine, artifacts go under `artifacts/cli/`, and display uses the journal observer in `execution/artifacts.py`. Observers only see persisted, sanitized records and must never block or change execution. Only the local fixture may prepare images without approval; SymPy preparation needs an exact approval file; `--live` is limited to M14's single-use authorization path. Replay must not import Docker, provider or SIE code.
- M14 live CLI execution lives in `cli/live.py` with checks in `evaluation/authorization.py`. `--live` is allowed only for `sympy__sympy-26063` and only with an operator-approved, single-use manifest. Repeat every identity and budget check before consuming it; consume it before any paid request; never build images or generate embeddings in this path. Unit tests must use the fakes in `LiveRuntime`; `tests/unit/conftest.py` blocks real network, Docker and repository-root live dispatch.
- M15 operator repositories load from a TOML file through `adapters/custom.py` (never added to `TASKS`); CLI code is in `cli/custom.py`, `cli/custom_live.py` and `cli/report.py`, with authorization models next to M14's in `evaluation/authorization.py`. PerfPilot never builds or pulls the operator's image; it runs the pinned `sha256` ID. Every custom image preparation needs an approval file (no fixture exemption). SIE indexing needs its own single-use `perfpilot_index_authorization` bound to the exact missing set and reservation. `optimize --config --live` is the only other live path: cache only, single use, bound to the config and spec digests. Keep M14's manifest fields and checks unchanged (the shared SIE ceilings apply to both). Custom live runs use a fresh baseline and cap SIE at their own reservation. Custom evidence stays in standalone reports under `artifacts/cli/custom/<id>/reports/`, not in the bundle or dashboard.
- M17 agent reliability: the model sees only run-scoped references (`FN-`, `SRC-`, `DEF-` plus a six-hex run namespace) from `agents/references.py`; stored results and journals keep canonical ids. Never resolve by guessing, never accept a reference from another run, and cite only content-exposed evidence. Reference mistakes return bounded feedback listing only references already shown, and still consume tool budgets. Hypothesis correction is the explicit `correct_investigation` node: at most two requests per run, same hypothesis ids, valid hypotheses unchanged, full revalidation, rejected attempts journaled. Provider transport retries live only in `provider.call_with_retry`: one extra physical attempt for eligible timeouts, connection and 5xx errors (never 429 or 4xx), each with its own reservation, rechecked after the cancellable backoff, within explicit phase request ceilings.
- M18 Superlinked generation lives in `agents/superlinked_provider.py`, `agents/model_contract.py` and `agents/combined_budget.py`; the smoke tool is `evaluation/smoke.py` with `perfpilot models smoke`. Approve models one at a time through a contract that binds model, reasoning, context, timeout, price basis and catalog digest. Never treat an unpublished price as zero; label operator ceilings as provisional and settle only from `X-SIE-Credits-Debited` (missing billing stays unresolved). Every SIE and Superlinked generation reservation must pass the combined ceiling under its file lock. Reasoning text is never stored. Superlinked runs require fresh baselines. Superlinked candidates travel as `patch_lines` (`agents/patch_lines.py`) and are rebuilt exactly on the host, never repaired; the canonical `CandidateProposal` and every patch rule stay unchanged. Workflow gates use the provider's `request_timeout_seconds` (90 s default). Do not send paid Superlinked requests while the key's spend limit is exhausted.
- M19 root-cause investigation lives in `profiling/opportunities.py` (deterministic analyzer) and `agents/investigation_policy.py`, gated by `investigation_policy` (`m18` default, bound in live manifests). Under `m18` keep prompts, tool outputs, schemas and selection byte-identical to M18. Analyzer leads are inferred questions: never sum cumulative times, never call an edge a call site, withhold invalid ratios, and keep local leads. Reviews and flags are advisory and never reject; the canonical `InvestigationResult` is unchanged. Hypothesis identity is the canonical cited evidence; the candidate cap and duplicate detection never change.
- M20 Studio is local-only: `studio/app.py` mounts the unchanged read-only API and binds through `perfpilot studio` on 127.0.0.1. Keep one-time session, Host, Origin and CSRF checks; only allowlisted child commands, single-use manifest approvals, bounded sanitized event streams and explicit cancellation may launch work. The public release image must exclude Studio and all execution code.

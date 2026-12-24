# PerfPilot

**[Live Dashboard](https://perfpilot-evidence-620483789265.asia-south1.run.app/)** · **[Demo Video](https://drive.google.com/file/d/167lqCnS36zlpYyjoqu2-arPn5NMb6d47/view)**

PerfPilot is a bounded autonomous performance engineering agent for approved Python benchmarks. Its two model roles investigate a bottleneck and propose patches; deterministic code checks, correctness tests, performance measurements, and a fresh final confirmation decide whether a candidate is accepted. No candidate is applied to the host repository automatically.

| Recorded result | Evidence |
| --- | --- |
| Real autonomous engineering evaluations | **3** SymPy cases |
| Independently verified optimizations | **2 of 3** intended cases |
| Best verified speedup in the three-case evaluation | **1.97×** on `sympy__sympy-26063` (the strongest later audited result is the separate 2.106× M19 run below) |
| Source discovery Recall@10 | **37.50% BM25 → 94.44% dense SIE**, across 12 frozen queries |
| Separate live repeat of `sympy__sympy-26063` (M14) | **1.924×** independently verified, 6.22 s → 3.23 s; not counted as a fourth case |
| Custom repository validation (M15–M17) | python-tabulate and sqlparse: 5 approved live investigations, **0 independently verified** (2 inconclusive, 2 without a candidate, 1 with two candidates verified and no significant improvement); separate from the three cases |
| Fully Superlinked-powered run (M19 Stage 1) | **2.106×** independently verified on `sympy__sympy-26063` with DeepSeek V4.1 Flash high (6.159 s → 2.924 s); differential audit matched; **$0.06941** total recorded inference |
| Product validation | **987 Python unit tests** (4 skipped) and **36 frontend tests** passing on `main` (GitHub Actions CI enabled); 38 Docker integration tests verified at M19/M23.1 |

The retrieval comparison measures code discovery on a frozen query set. It does **not** establish that SIE alone caused the downstream benchmark speedups. The four-way ablation, including lexical wins and ranking regressions, is in the [evaluation report](docs/evaluation.md).

## What the agent does

1. The operator fixes the benchmark revision, Docker image, workload, tests, protected paths, budgets, and approved source scope.
2. PerfPilot establishes a correctness and timing baseline, profiles it, and builds an AST-aware source index. BM25, SIE embeddings, reciprocal rank fusion, and SIE reranking support code discovery; exact source lookup keeps runtime identities anchored.
3. One LangGraph workflow lets an investigation role form evidence-linked hypotheses and an optimization role propose up to three patches. The host validates tool arguments and diffs and blocks prohibited operations.
4. Each candidate is checked in a fresh container. Acceptance requires correctness, stable measurements, a conservative observed speedup band above the 1.05× minimum, and independent confirmation of the exact patch against a refreshed baseline. Rejection feedback may return to investigation or candidate generation.
5. The result and complete verdict remain available for human review. External application is a separate decision.

Generation can use OpenAI, Gemini or a Superlinked model contract (M18). The opt-in M19 policy adds deterministic caller-chain analysis of the profile and structured call-context tools, so the agent asks why expensive work happens before optimizing the hotspot itself.

**Release validation (M23–M25):** on `main`, **987 unit tests** (4 skipped) and **36 frontend tests** pass with `ruff`, `mypy`, frontend `lint`/`typecheck`/`build`, and `uv build` clean; GitHub Actions CI runs the same offline Python and frontend checks on `push` to `main` and `pull_request`. The two CLI menu tests that previously depended on a local LLM/SIE ledger are now stubbed and pass in a clean clone. In M23.1, 39 Docker integration tests passed (38 + 1 fixture rerun). The default `m18` investigation policy reproduces M18 prompts and tool outputs exactly, and `differential_policy` defaults to `"off"` for backward compatibility. Timing-sensitive Docker tests can still vary on a loaded host.

See the [architecture diagram](docs/architecture.md), [measurement and case results](docs/evaluation.md), and [reproduction guide](docs/reproduction.md).

## Real benchmark outcomes

| Case | Environment | Correctness | Performance verdict |
| --- | --- | ---: | --- |
| `sympy__sympy-26063` — symbolic matrix solve | Official image | 457 passing tests | **1.971×**, independently verified; 49.28% runtime reduction |
| `sympy__sympy-26710` — prime counting | Official image | 12 passing tests | **1.307×**, independently verified; 23.48% runtime reduction |
| `sympy__sympy-24884` — assumptions inference | **Dependency-corrected NumPy 1.26.4** image | 1,925 passing tests | **1.049× initial point estimate only**; observed band 0.978–1.142× crosses the threshold, so **inconclusive**. No independent confirmation. |

The geometric mean is **1.605× across the two independently verified cases only**. The third case remains in the denominator for the **2/3** real-task success rate. Its original official image failed the untouched baseline; the corrected evaluation is labeled separately. A controlled live fixture also remains inconclusive. No historical reference solution was used as a PerfPilot result.

## Fully Superlinked-powered result (M18–M19)

PerfPilot can now use Superlinked for generation as well as retrieval. In M19 Stage 1, DeepSeek V4.1
Flash with high reasoning, served by Superlinked SIE Serverless, ran the whole autonomous workflow
on `sympy__sympy-26063` with SIE retrieval over the cached index, under the opt-in
`investigation_policy="m19"`.

| Measure | Result |
| --- | --- |
| Host verdict | **accepted**; independent confirmation against a fresh baseline at **2.106×** |
| Fresh baseline → candidate | **6.159 s → 2.924 s** median; observed speedup band **2.007–2.219×** |
| Protected correctness | **457** tests passed in candidate and final verification |
| Additional audit | **307** differential cases identical to the original; **655** upstream SymPy tests and **28** doctests passed on both versions |
| Recorded inference cost | **$0.06941**: $0.06724 generation (12 requests, settled from Superlinked billing headers) plus $0.00217 SIE retrieval |

Limitations:
- This is one stochastic run. M19 is not shown to be better than the default M18 policy: in one
  matched pair on the same task, the M18-policy run was confirmed at **2.569×** and the M19-policy
  run at 1.881×.
- The 2.569× M18-arm candidate is **not semantically equivalent** to the original. In the same
  differential diagnostic, two cases differ: non-`Basic` and string inputs no longer raise
  `AttributeError`. The protected tests do not cover this.
- The Stage 1 patch is labeled with its `eliminate` hypothesis, but it implements a single
  name traversal and a scalar indexing fast path. The elimination hypothesis was not implemented.
- An earlier GPT-6.2 Sol candidate (M18 E4) measured about 148× in one verification, but it was
  **inconclusive** and its re-verification ended with `baseline_invalid`. It remains **unverified**,
  and no speedup is claimed for it.

Details: [M19](docs/milestones/M19.md), [M19 release summary](docs/milestones/M19-release.md),
[Superlinked provider](docs/superlinked-provider.md) and [M18](docs/milestones/M18.md).

## Self-service evaluation: JMESPath (M22.1)

This is a separate, later evaluation, **not part of the three-case SymPy evaluation above**. It
does not change the 2/3 success rate or the 1.605× geometric mean. The operator onboarded an
unfamiliar repository, `jmespath/jmespath.py` at `2812594e69d4`, entirely through Studio: they
wrote the workload and configuration, built the image, prepared derived images and indexed the
source. They then started one live run with Superlinked DeepSeek V4.1 Flash and the M19 policy.

| Measure | Result |
| --- | --- |
| Host verdict | **accepted**; independent confirmation against a fresh baseline at **1.129×** (initial verification 1.140×) |
| Fresh baseline → candidate | **0.2757 s → 0.2442 s** median; observed band **1.072–1.180×**; 11.43% runtime reduction |
| Correctness | **991** tests passed, 0 failed, 1 skipped |
| Candidates | 1 rejected before execution (malformed patch); 1 accepted, changing `Parser._expression` in `jmespath/parser.py` |
| Additional audit | **6,908** expressions (908 upstream compliance cases plus 6,000 generated) give identical parse trees, results and errors on the original and patched code |
| Recorded cost | **$0.05091** LLM (12 requests, adapter estimate) plus **$0.00061** SIE retrieval; 141.82 s |

The patch replaces a per-token `getattr` handler lookup with a dispatch table cached per class.
Limitations: this is one run on one repository. The cached table ignores handlers attached to
individual parser instances and misses handlers added to a class after its first parse. The
protected tests do not cover either case. Evidence (accepted patch, report and differential
probe): [M22.1 evidence](docs/milestones/M22.1-evidence/README.md).

## Recent capabilities (M23–M25)

These additions are separate from the three-case SymPy evaluation above and do not change its **2/3** success rate or **1.605×** geometric mean.

- **M23 — One-click Studio orchestration ([M23](docs/milestones/M23.md)):** single-use parent authorization across build, derived images, fresh paid SIE indexing (263 chunks, `$0.002920`), and live optimization. End-to-end TextDistance Studio run independently confirmed at **1.294×** (`0.5152 s → 0.3981 s`, 400/400 tests passed, `$0.03464` settled); the M23 Tabulate run remains audit-failed.
- **M24 — Automated workload discovery, generation & validation ([M24](docs/milestones/M24.md)):** deterministic repository discovery, offline JSON/benchmark-script adapters, bounded single-use AI generation fallback, Studio UI with overwrite guard, AST static check, and isolated container validation/calibration. Validated end-to-end on unseen clone `uiri/toml` (`local-toml-bf0a90`): 1 bounded AI request (`deepseek-ai/DeepSeek-V4.1-Flash-1017`, `$0.00402` settled), clean `git archive` Docker build, `valid=true`, repeatable, CV `4.31%`.
- **M25 — Isolated differential verification ([M25](docs/milestones/M25.md)):** deterministic compliance/adversarial corpora, baseline repeatability oracle freeze, fail-closed opt-in `differential_policy` (`"off"` default; `"advisory"` / `"required"`) wired into live CLI/Studio runs, CLI reports, and Studio UI (`Differential-confirmed` vs `Test-confirmed` vs `Not confirmed`). Live Docker-isolated post-hoc audits passed `16/16` (`0` mismatches, `1.297 s`) on `local-jmespath-py-6dda38` and `36/36` (`0` mismatches, `2.028 s`) on `local-textdistance-6bd19c`.

## Explore the historical evidence offline

The read-only dashboard is also available at [the public historical viewer](https://perfpilot-evidence-620483789265.asia-south1.run.app/). It serves the versioned bundle [`demo/evidence-m19/`](demo/evidence-m19/) (Cloud Run revision `00007-qed`) and does not start benchmarks, providers or the optimization workflow. That bundle is the original [`demo/evidence/`](demo/evidence/) plus the M19 Stage 1 run as a second labeled demonstration; the three-case records and statistics are byte-identical. See [deployment](docs/deployment.md#m19-dashboard-deployment--versioned-evidence-bundle).

The featured demonstration is the M19 Stage 1 run described above. The dashboard shows its model and investigation policy, runtime measurements, both candidate patches, all tool calls and SIE searches, correctness results, the independent confirmation, the semantic audit and the hypothesis-to-patch alignment limitation. The related 2.569× (not semantically equivalent), 1.881× and ~148× (unverified) results are listed separately with their status.

The earlier demonstration is a live autonomous CLI run of `sympy__sympy-26063` on December 6, 2026, started from the interactive menu with real Docker baseline and profiling, Superlinked SIE retrieval and OpenAI `gpt-6.2-sol`. It recorded a 1.924× independently verified speedup (6.22 s → 3.23 s median workload time), 457 passing correctness tests, 24 tool calls, 8 model requests, $0.147 total recorded inference cost (including the estimated LLM cost) and zero new source embeddings. It is a separate repeat investigation, not one of the three evaluation cases, and it is included in the bundle as a labeled demonstration; see [M14](docs/milestones/M14.md#live-demonstration-run). The [original demo video](https://drive.google.com/file/d/1uv-8vjP9D5fEYYlJWH75eEoVkV3G1GpY/view) shows this recorded run, with long waits sped up and labeled. The current [demo video](https://drive.google.com/file/d/167lqCnS36zlpYyjoqu2-arPn5NMb6d47/view) features the M19 run.

The repository includes a sanitized, hashed [demo bundle](demo/evidence/). Historical replay starts no benchmark, Docker container, or paid inference request. After the first dependency installation, browsing needs no network access or credentials.

Prerequisites: Python 3.12, [uv](https://docs.astral.sh/uv/), Node.js 24, and pnpm 10.

```sh
uv sync --locked
uv run python examples/dashboard_demo.py serve --bundle demo/evidence-m19   # or demo/evidence for the M14.1 release
```

In a second terminal:

```sh
cd frontend
pnpm install --frozen-lockfile
pnpm dev
```

Open [http://127.0.0.1:5173](http://127.0.0.1:5173). The API listens on `127.0.0.1:8000`; Vite proxies `/api` to it. The dashboard has four sections. **Overview** explains PerfPilot and its results. **Investigations** opens each of the three benchmark runs and the separate live repeats, with Summary, Timeline, Patch and Proof tabs; the summary's expandable sections hold the full findings, the runtime profile (both rankings, direct calls and source), the attributed SIE searches and run identifiers. **Evaluation** covers the three tasks, the inconclusive #24884 result and the SIE ablation, including per-query results and index reuse. **Safety** shows each control with its recorded evidence, the observed denials, the ten deterministic probes, each live run's own limits and accounting and the historical ledger snapshot. The bundle is a recorded snapshot, not a live optimization session. See [demo provenance](demo/README.md), [reproduction instructions](docs/reproduction.md) and [deployment preparation](docs/deployment.md).

Captures of the deployed dashboard (revision `00007-qed`): [overview](docs/assets/m19/overview.png), [featured M19 run](docs/assets/m19/overview-live-run.png), [M19 hypothesis reviews and SIE searches](docs/assets/m19/m19-summary.png), [timeline](docs/assets/m19/m19-timeline.png), [accepted patch](docs/assets/m19/m19-patch.png), [independent confirmation](docs/assets/m19/m19-proof.png), [evaluation](docs/assets/m19/evaluation.png) and [safety](docs/assets/m19/safety.png). The M14.1 captures remain in [`docs/assets/`](docs/assets/overview.png).

![PerfPilot overview: 1.97× best verified speedup in the three-case evaluation, 2 of 3 benchmark tasks verified, 94.44% SIE Recall@10](docs/assets/m19/overview.png)

![Featured M19 run: 2.106× independently verified on #26063 with DeepSeek V4.1 Flash through Superlinked, with its audit and limitations](docs/assets/m19/overview-live-run.png)

## Developer CLI

### Local Studio (M20–M22.1)

Build the frontend, then start the operator-only Studio on loopback:

```sh
cd frontend && pnpm build && cd ..
uv run perfpilot studio
```

With no arguments, Studio listens on `127.0.0.1:8765`. It serves `demo/evidence-m19` when that bundle is present and valid, and falls back to `demo/evidence` otherwise. It discovers `repositories/` and `repository_configs/` under the working directory (or `--root`). The startup line names the bundle and the number of repositories found. `--port`, `--bundle`, `--root` and `--artifacts` override the defaults, for example `uv run perfpilot studio --port 9000 --bundle demo/evidence`.

Open the one-time `http://127.0.0.1:8765/studio#token=…` URL printed in the terminal. Studio is a six-step guided workflow. Continue stays disabled until each step's real prerequisite holds:

1. **Repository.** Choose a registered repository, or validate a draft configuration.
2. **Environment.** Read-only previews of the Dockerfile or environment specification, the trusted workload, the configuration and the correctness test selection.
3. **Docker image.** The local image ID, pinned ID and revision. Confirm reuse of the prepared image; custom repositories must also pass `perfpilot repo check`. This step never builds or pulls; a missing image shows the preparation command, and local repositories are built from step 1.
4. **Retrieval index.** A free `perfpilot repo index` readiness check that reports cached and missing Superlinked embeddings. It never transmits source.
5. **Investigation.** Baseline profile, autonomous optimization or scripted run. Provider, model contract (Superlinked DeepSeek V4.1 Flash high preselected), M18 or M19 policy, and the LLM ceiling.
6. **Review and start.** Free preflight, then manifest review. A preflight that wrote a manifest is shown as *Awaiting operator approval*. Type the confirmation phrase to approve, then start the single-use run. Events stream live and the job can be cancelled; closing the browser does not cancel it.

| Repository | Workflow in Studio |
| --- | --- |
| SymPy `sympy__sympy-26063` | Profile and autonomous optimization (index checked by the preflight) |
| python-tabulate `tabulate-format` | Repository check, index check, profile and autonomous optimization |
| sqlparse `sqlparse-format` | Repository check, index check, profile and autonomous optimization |
| SymPy 26710 and 24884 | Preparation files only; recorded evaluation results are on the public pages |
| Scripted fixture | Real Docker verification with scripted model responses, no paid inference |
| Your repositories in `repositories/<name>` | Once registered: repository check, index check and paid indexing approval, profile, autonomous optimization and the optimization report |

**One-click optimization (M23, development branch `m23-one-click`).** Studio opens on *Environment preparation*: pick a repository, edit the three files, choose model, policy, ceilings and deadline, then review the parent plan and approve it once. Preparation, indexing within the ceiling, the preflight and the live run then proceed automatically, and the report opens when the run ends. Any identity mismatch or over-budget step stops the run without approving anything. *Advanced mode* is the workflow below. See [M23](docs/milestones/M23.md).

**Self-service onboarding of your own repository (M22).** No code or registry change is needed:

1. Clone or copy a Python project into `repositories/<name>` and commit or stash local changes. Preparation needs a clean, pinned revision.
2. In step 1, click **Refresh repositories**. Studio shows the revision, working-tree status, packages, dependency manifests, tests, benchmarks and Dockerfiles. Discovery reads files and Git metadata with repository-controlled Git configuration refused. It never runs repository code.
3. Click **Prepare**, then **Analyze repository**. Studio proposes a Dockerfile, a workload template and `perfpilot.toml` from deterministic templates. Tests, benchmarks and docs are never proposed as editable. Write a real `workload()`, narrow the test selection, and **Save configuration** to `repository_configs/<id>/`. Your repository's files are never modified.
4. Review the build plan: Dockerfile, pinned `git archive` snapshot, build context, base images, network use and limits. Type its phrase to **Prepare Docker image**. The image ID is pinned in the configuration, and the repository is registered.
5. **Check derived images** and approve the verify, profile and snapshot image preparation.
6. Click **Continue in the guided workflow**. Step 4 checks the Superlinked index. Missing embeddings produce a paid indexing request that you approve separately, with its maximum spend shown. Steps 5–6 run the free preflight, the typed approval and the live run.

`repositories/` (except its README) and `repository_configs/` are git-ignored. AI-assisted file generation is not implemented. See [M22](docs/milestones/M22.md).

**Optimization reports (M22.1).** When a live custom-repository run finishes, click **View optimization report**. Earlier runs are listed under **Completed local investigations**, rebuilt from the run artifacts after any restart. The report shows:
- the repository revision and the host verdict
- the independently confirmed speedup, timing samples, CV and observed band, and test results
- hotspots, the Superlinked retrieval trace, and labelled model hypotheses
- each candidate's digest, verdict and highlighted diff, plus accounting

A patch downloads as *confirmed* only when it is the exact candidate that passed independent confirmation. The engineering report (`report.md`) can be downloaded too. Patches are never applied to your repository. See [M22.1](docs/milestones/M22.1.md) for the first self-service result: JMESPath, 1.129× confirmed, 991 tests.

Current limitations:
- The built-in repository list is a fixed server-side allowlist (`src/perfpilot/studio/repositories.py`). *Validate a draft configuration* only checks a pasted `perfpilot.toml` and workload in a temporary directory. It does not register, save, build or run anything.
- Studio builds an image only through the reviewed, typed-approval *Prepare Docker image* action for local repositories, and starts paid indexing only after a separate typed approval. It never pulls images itself (a missing base image is pulled by Docker during an approved build), and registered tasks' images are always prepared outside Studio.
- Approval and live start reuse the CLI's single-use authorization. Studio additionally refuses custom manifests whose config, spec, workload or image identity changed after preflight.

The public `perfpilot serve` dashboard stays read-only; the release Docker image contains only the evidence API and historical bundle. See [M20](docs/milestones/M20.md), [M20.1–M20.2](docs/milestones/M20.1-M20.2.md), [M21](docs/milestones/M21.md), [M22](docs/milestones/M22.md) and [M22.1](docs/milestones/M22.1.md) for the security boundary and validation.

`uv sync --locked` installs a `perfpilot` command. It wraps the same engine functions as the scripts in `examples/`.

Run `uv run perfpilot` with no arguments in an interactive terminal to open an arrow-key menu.
- Every capability is listed. Fixture runs are labelled SCRIPTED and replays are labelled RECORDED.
- "Live autonomous optimization" runs `sympy__sympy-26063` with paid inference. It needs an operator-approved, single-use authorization manifest and shows the maximum cost for confirmation first. Other tasks are listed as unavailable for live runs, with the reason.
- Before running, each action shows the exact direct command it will run and asks for confirmation where Docker or a server is involved.
- When it finishes, you return to the menu.

If arrow-key prompts are unavailable, the menu falls back to numbered prompts; `PERFPILOT_MENU=numbered` forces them. For screen recording in terminals that don't answer cursor-position requests, run `PROMPT_TOOLKIT_NO_CPR=1 uv run perfpilot` to avoid prompt-toolkit's CPR warning. Without a terminal, `perfpilot` with no arguments prints usage and exits 2. Direct commands are unchanged; run them from the repository root:

```sh
uv run perfpilot doctor                                   # read-only prerequisite checks
uv run perfpilot tasks                                    # approved task allowlist
uv run perfpilot replay --task sympy__sympy-26063 --speed 20   # recorded playback, no execution
uv run perfpilot optimize --task algorithmic-fixture-v2   # real Docker, scripted model responses
uv run perfpilot verify --task algorithmic-fixture-v2 --patch candidate.diff
uv run perfpilot profile --task algorithmic-fixture-v2
uv run perfpilot runs
uv run perfpilot serve                                    # read-only viewer on 127.0.0.1:8000
```

- **Output:** events from the existing journal appear as they happen, each tagged with its source: host, Docker, tool, model or scripted. Add `--plain` for line output or `--json` for JSONL.
- **Exit codes:** documented in `perfpilot --help`. An inconclusive result exits 4; it is never reported as success.
- **Live and SymPy limits:** among the registered tasks, live autonomous optimization is available only for `sympy__sympy-26063` (operator repositories have their own live path; see below). `optimize --live` first runs a free preflight and writes a pending authorization manifest; a run needs that manifest approved by the operator, and each manifest is single use. A SymPy `verify` or `profile` that would prepare a new image requires an operator approval file.
- **Fixture results:** the fixture uses scripted model responses and is not one of the three real cases. Its `verify` verdicts vary with measurement noise and are not independently verified optimizations.
- **Ctrl+C:** the first Ctrl+C (or SIGTERM) cancels the run. Repeated presses are acknowledged and ignored while the run removes its own containers, up to 180 s, and then the CLI exits 130 with the cleanup outcome. SIGKILL, host crashes and Docker daemon failures are not covered; `perfpilot doctor` reports leftover containers.
- **Paths:** defaults resolve from the working directory (`demo/evidence`, `artifacts/cli`, `.env.local`, the LLM ledger). From elsewhere, pass `--root <checkout>`, or `--bundle` and `--artifacts` explicitly; `doctor` prints the resolved paths. Credentials come only from the environment and `<root>/.env.local`.
- **Platform:** Linux with a Linux Docker Engine. Native Windows execution is unsupported and has not been validated; the measurement lock uses `fcntl`.
- **Details:** see [M13](docs/milestones/M13.md) and, for live runs, [M14](docs/milestones/M14.md).

### Live quick start: Superlinked generation and the M19 policy

The `--provider` default is still `gemini`. Superlinked generation is selected explicitly through an
operator model contract, and the M19 investigation policy is opt-in (`m18` is the default). Every
live run is a free preflight that writes a pending single-use manifest. You review and approve it,
then execute it; the run repeats every identity, catalog and budget check before any paid request.

```sh
# Free compatibility check of a model contract (synthetic fixture, single-use manifest)
uv run perfpilot models smoke --model-contract examples/models/deepseek-v4.1-flash-high.json
# Free preflight for a live run (writes artifacts/cli/authorizations/<id>.json)
uv run perfpilot optimize --task sympy__sympy-26063 --live --provider superlinked \
  --model-contract examples/models/deepseek-v4.1-flash-high.json --llm-run-usd 2 \
  --investigation-policy m19
# After reviewing the manifest and setting "authorization_status": "approved"
uv run perfpilot optimize --task sympy__sympy-26063 --live \
  --approval artifacts/cli/authorizations/<id>.json
```

- **Providers:** OpenAI `gpt-6.2-sol` (medium) is the reference provider; DeepSeek V4.1 Flash high
  through Superlinked is experimental; GLM-5.4 is deferred. A model contract pins the model,
  reasoning, timeout, price basis and catalog digest. An unpublished price must be an
  operator-declared ceiling, and settlement uses only Superlinked's billing header.
- **Spending:** every SIE and Superlinked generation reservation passes a combined $20 Superlinked
  ceiling under one file lock. The LLM ceilings ($10 per run, $20 cumulative) still apply, and
  unresolved reservations always count.
- **M19 policy:** host-computed caller-chain leads (labeled as inferred), structured
  `get_profile` and `get_call_context` views, an inline advisory self-review, outcome-aware
  hypothesis selection and a caller-context discovery query. It adds no model requests. Under
  `m18`, prompts, tool outputs and selection are unchanged.

## Custom Python repositories (M15)

PerfPilot can also investigate a Python repository you choose. You describe it in a TOML file
(the image ID, a trusted workload, pytest selections and path rules) and build its Docker image
yourself. PerfPilot pins the image by its immutable ID and never builds, pulls or reads your host
checkout. The [guide](docs/custom-repositories.md) covers the format, the example Dockerfile and
every approval; [`examples/custom/tabulate/`](examples/custom/tabulate/) is a worked example.

```sh
uv run perfpilot repo check   --config examples/custom/tabulate/perfpilot.toml   # read-only
uv run perfpilot profile      --config F [--approval A]     # baseline profile
uv run perfpilot verify       --config F --patch P [--approval A]
uv run perfpilot repo index   --config F [--image-approval S] [--approval M]   # SIE indexing
uv run perfpilot optimize     --config F --live [--provider openai|superlinked --model-contract C] [--investigation-policy m19] [--approval M]
uv run perfpilot repo report  --config F --run RUN_ID      # standalone report, no execution
```

- **Approvals:** every new prepared image needs an approval file. SIE indexing and the live run
  each need their own single-use manifest, written by a free preflight and approved by you. The
  index manifest binds the exact missing embedding set and its cost; the live manifest binds the
  config and spec digests, images, index and budgets, and runs cache only.
- **Budgets:** live runs keep the $2 LLM per-run cap. Custom live manifests cap SIE spend at the
  run's own retrieval reservation, inside the shared cumulative SIE ceilings ($20, 500 M tokens,
  10,000 requests); unresolved reservations always count.
- **Baselines:** custom live runs re-measure the baseline at the start instead of reusing a cached
  one. Acceptance thresholds and independent confirmation are unchanged.
- **Evidence:** results go to standalone reports under `artifacts/cli/custom/<id>/reports/`. They
  are not part of the three-case evaluation, the evidence bundle or the dashboard.
- **Results so far:** two approved python-tabulate investigations, both **inconclusive**. Both
  found the same `_type` change, measured at about 1.05× against a fresh baseline, which is at the
  acceptance threshold; no speedup is claimed. See [M15](docs/milestones/M15.md).
  Two approved sqlparse 0.6.1 investigations produced no candidate: one ended on a provider
  timeout, the other when the host refused a hypothesis citing a malformed runtime ID. See
  [M16](docs/milestones/M16.md). After the M17 reliability changes, a third sqlparse run made
  no reference errors and verified two candidates: one patch did not apply, and the other
  passed all 512 tests at 0.998× (no significant improvement). See
  [M17](docs/milestones/M17.md).
- **Agent reliability (M17):** the model sees short run-scoped evidence references
  (`FN-`, `SRC-`, `DEF-`) instead of hashes; stored results keep canonical ids. Reference
  mistakes get bounded, correctable feedback; an investigation with bad references can be
  corrected at most twice; and one timed-out or failed provider transport request can be retried
  once, with its own reservation and within the deadline and request budgets. Correction and
  retry are validated by simulations; the live run did not need them.
- **Limits:** two example repositories on one machine with an operator-written workload. Retrieval
  quality on custom repositories is not evaluated. The workflow can spend every candidate slot on
  one hypothesis.

## Safety and limits

Agents receive bounded search and source tools, not an arbitrary shell or filesystem. Candidate patches can change approved existing source files only inside isolated evaluation environments. Tests, trusted workload configuration, evaluation resources, and host repository files are protected. Model findings are labeled as model generated; host workflow state supplies authoritative verdicts and termination reasons. Ten simulated adversarial probes exercised specific denials, and the 24884 run recorded a real duplicate-patch denial. These controls do not establish comprehensive malicious-code or prompt-injection resistance. The Docker runner is not a public hostile-code sandbox.

Current scope is the approved SymPy benchmarks, the controlled fixture and operator-configured repositories (M15), not unattended repository onboarding or production deployment. Model findings and self-reviews are advisory; only host verification decides a verdict. Live optimization runs from the CLI for `sympy__sympy-26063` with a single-use operator authorization; the dashboard does not launch runs. The public viewer is read-only. New source transmission, inference spending and external patch application require separate operator decisions.

## Repository guide

- `src/perfpilot/`: execution, benchmarking, profiling, retrieval, agents, evidence evaluation, and read-only API.
- `frontend/`: React investigation workspace.
- `demo/evidence/`: portable recorded evidence with manifest hashes and SymPy license (M14.1 release).
- `demo/evidence-m19/`: the versioned bundle served by the dashboard, adding the M19 Stage 1 demonstration.
- `examples/custom/`: operator repository configs (fixture, python-tabulate and sqlparse).
- `examples/models/`: Superlinked model contracts (DeepSeek V4.1 Flash experimental; GLM models deferred).
- `tests/`: unit and Docker integration suites.
- `docs/`: [architecture](docs/architecture.md), [evaluation](docs/evaluation.md), [reproduction](docs/reproduction.md), [custom repositories](docs/custom-repositories.md), [Superlinked provider](docs/superlinked-provider.md), [roadmap](docs/roadmap.md), and milestone evidence.

PerfPilot is [MIT licensed](LICENSE). Exported SymPy excerpts and generated diffs are accompanied by the [SymPy license](demo/evidence/SYMPY-LICENSE.txt) and [third-party notices](THIRD_PARTY_NOTICES.md).

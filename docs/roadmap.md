# PerfPilot roadmap

Updated December 7, 2026. The Infer-a-Thon submission deadline is December 7, 2026. Detailed decisions and evidence remain in [`docs/milestones/`](milestones/).

| Milestone | Outcome | Status |
| --- | --- | --- |
| M0 | SWE-fficiency feasibility and benchmark selection | Completed before repository initialization |
| [M1](milestones/M1.md) | Isolated Docker execution with constrained paths and commands | Approved |
| [M2](milestones/M2.md) | Correctness and reproducible performance verification | Approved |
| [M3](milestones/M3.md) | Baseline-only profiling with distinct runtime identities | Approved |
| [M4](milestones/M4.md) | AST source retrieval with BM25, SIE embeddings, fusion and reranking | Approved |
| [M5–M7](milestones/M5-M7.md) | Bounded two-role optimization workflow with host-controlled verification | Implementation approved; controlled fixture inconclusive |
| [M8–M9](milestones/M8-M9.md) | Safety controls and three real SymPy evaluations | Two independently verified optimizations; one inconclusive |
| M10 | General repository onboarding | Deferred |
| [M11](milestones/M11.md) | Read-only API and historical investigation dashboard | Approved |
| [M12A](milestones/M12.md) | Local release package, portable evidence and final validation | Prepared locally; no publication |
| M12B | Public read-only deployment preparation and deployment | Deployed to Cloud Run; redeployed December 6 with audit fixes (revision 00002) and December 7 with the M14.1 dashboard (revision 00003) |
| M12C | Publication and final submission | Final [demo video](https://drive.google.com/file/d/1uv-8vjP9D5fEYYlJWH75eEoVkV3G1GpY/view) and [presentation](https://docs.google.com/presentation/d/1PN9mmdo2j-n6s-XvE43wy_YifGUJHjeP/edit) published |
| [M13](milestones/M13.md) | Unified developer CLI with progressive event output and terminal replay | Released locally and feature-frozen: offline CLI, live event output, replay, interrupt hardening (M13.1), interactive menu (M13.2); 513 tests passing at release. Fixture measurement fix and native Windows support deferred; not yet published |
| [M14](milestones/M14.md) | Live autonomous CLI execution with single-use operator authorization | Implemented for `sympy__sympy-26063` only; one approved live run independently verified at 1.924×; 519 unit and 37 Docker integration tests passing. Not added to the three-case evaluation; not yet published |
| [M14.1](milestones/M14.md#m141--dashboard-redesign-and-evidence-integration) | Dashboard redesign and M14 evidence integration | Complete and approved: four-section dashboard; live run exported as a separate demonstration; 565 tests passing (521 unit, 37 Docker integration, 7 frontend); committed (`d97c1b1`), pushed and deployed to Cloud Run revision `00003-gin` (see [deployment](deployment.md)) |
| [M15](milestones/M15.md) | Custom Python repository onboarding (TOML config, operator-built image, separate index and live authorizations) | Implemented; python-tabulate indexed; two approved live runs, both inconclusive (effect about 5%, at the 1.05× threshold); no speedup claimed |
| [M16](milestones/M16.md) | External repository validation: sqlparse 0.6.1 | Final: one xfail test excluded with approval; valid baselines; indexed (329 chunks, $0.0034); two live runs with real SIE retrieval, ended by a provider timeout and by a host-refused unsupported reference; no candidate, no speedup claimed |
| [M17](milestones/M17.md) | Agent reliability: typed run-scoped evidence references, recoverable tool errors, bounded hypothesis correction, provider transport retry | Committed on branch `m17-agent-reliability` (`0f0ccd5`), not merged; simulations plus one live sqlparse run: no reference errors, 2 candidates verified, no speedup (0.998×) |
| [M18](milestones/M18.md) | Model-configurable Superlinked generation provider ([guide](superlinked-provider.md), [release summary](milestones/M18-release.md)) | **Experimental release** on branch `m18-superlinked-provider`, not merged or deployed. GPT-6.2 Sol medium remains the reference; DeepSeek V4.1 Flash high is experimental; GLM-5.4 is deferred (investigation timeouts). SymPy 26063 comparison E1–E4 and re-verification E5: no verified speedup (E4 preliminary 0.042 s vs 6.219 s; E5 `baseline_invalid`) |
| [M19](milestones/M19.md) | Root-cause-aware investigation: deterministic caller-chain analyzer, structured tool views, generic investigation policy with inline advisory review, outcome-aware hypothesis selection and caller-context retrieval, all behind `investigation_policy` (default `m18`) | Implemented on branch `m19-root-cause-investigation`, not merged. Schema smoke passed; Stage 1 (DeepSeek V4.1 Flash high, M19 policy, SymPy 26063) accepted and confirmed at 2.106×; candidate audit found no discrepancy; matched pair: M18 policy 2.569×, M19 policy 1.881×, both confirmed; no policy superiority shown; sqlparse not started |
| [M20](milestones/M20.md) | Recorded replay and local operator Studio | Replay implemented; local Studio wired with authenticated loopback API, manifest review and live job workspace. Public deployment remains a separate release step. |

PerfPilot accepts an optimization only after correctness, reliable performance evidence and fresh independent verification of the exact patch. Models propose; host-controlled code validates. No candidate is automatically applied to the host repository. Original benchmark images, failed attempts, cumulative ledgers and ignored operator artifacts remain preserved.

M12A adds release documentation and a portable historical demo. It authorizes no new benchmark, paid inference, push, deployment or external submission. M12B must not expose the optimization engine, Docker daemon, inference credentials or writable accounting databases. The final [demo video](https://drive.google.com/file/d/1uv-8vjP9D5fEYYlJWH75eEoVkV3G1GpY/view) and [presentation](https://docs.google.com/presentation/d/1PN9mmdo2j-n6s-XvE43wy_YifGUJHjeP/edit) are published.

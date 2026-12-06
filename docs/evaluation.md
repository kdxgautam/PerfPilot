# Evaluation and evidence

PerfPilot attempted three intended real SymPy tasks. All three reached autonomous candidate generation and deterministic verification; **two of three** produced independently verified optimizations. The controlled algorithmic fixture was separately tested but remains inconclusive. These results are recorded historical evaluations, not a claim about performance on arbitrary repositories.

| Task and workload | SymPy revision | Environment | Proposals | Correctness | Initial measurement | Independent confirmation | Verdict |
| --- | --- | --- | ---: | ---: | --- | --- | --- |
| [26063](../demo/evidence/runs/54de8f1810c8407a857af5d24ebda584.json): symbolic matrix solve and parameter-name traversal | `93ceab17149ed2d92e614b1916803624f6577d32` | Official image | 2 | 457 passes | Candidate 2: 1.830× | **1.971480×**; 5.987 s baseline → 3.037 s candidate | Verified; 49.28% runtime reduction |
| [26710](../demo/evidence/runs/390e00e607794e4daa0d4c572b6486c1.json): prime counting | `ce4fbc144c757f16bd3e80082ead6375a302de34` | Official image | 1 | 12 passes | 1.260× | **1.306845×**; 2.163 ms baseline → 1.655 ms candidate | Verified; 23.48% runtime reduction |
| [24884](../demo/evidence/runs/3811b7d923584dc2954fab09e17a390f.json): assumptions inference | `ee255925dca1ac582644b8c88ebfcf89ef9bcf1f` | **Dependency-corrected NumPy 1.26.4 image** | 2, second denied as a duplicate | 1,925 passes | **1.048816× point estimate**; 93.816 ms baseline → 89.450 ms candidate; observed band 0.978–1.142× | **None** | Inconclusive; band crosses 1.05× minimum |

The first 26063 proposal failed candidate verification; its second proposal passed initial and fresh final verification. The 24884 official image's untouched baseline had three NumPy-related errors. A separately approved dependency correction changed NumPy 2.2.6 to 1.26.4 without changing the tests or workload. The corrected baseline passed before candidate evaluation. The 24884 result is **not** an unchanged official-image SWE-fficiency result and has no independently confirmed speedup. All attempts, including the duplicate denial, remain in the release records.

The two verified speedups have a **1.60512× geometric mean, with a denominator of two verified cases**. The task success rate has the full intended denominator: **2/3**. Historical expert reference patches are not PerfPilot outcomes. Original artifacts and detailed environment fingerprints remain operator-owned; the portable release bundle contains the sanitized verification and evaluation records.

## Measurement policy

M2 first establishes an untouched correctness and performance baseline. Each candidate is checked in a fresh container against protected tests and a fixed timed callable. The maximum allowed coefficient of variation is **5%**, the minimum speedup is **1.05×**, and the conservative observed speedup band must clear the threshold. Acceptance requires an independent run of the **exact selected patch** against a refreshed baseline. The observed band is a range derived from retained samples, **not a statistical confidence interval**. The 24884 point estimate alone could not establish acceptance.

### Known measurement limitations

- **24884 times a random input.** The trusted SWE-fficiency workload calls `randMatrix(5)` without a seed. In the corrected 24884 image, `randMatrix` uses `random.Random(None)`, and two consecutive calls returned different matrices. Each sample runs in a fresh container with one iteration, so baseline and candidate samples time different matrices. This plausibly widened the 0.978–1.142× band. A wider band makes acceptance harder, so it cannot produce a false acceptance, but the 24884 measurement is not input-reproducible. The workload was left unchanged because it is trusted benchmark input.
- **26710 runs 1,000 calls in one process.** Its setup calls SymPy's `clear_cache()`, which clears only SymPy's own caches. A candidate that added `functools.lru_cache` or module-level memoization to the timed path would make later iterations nearly free while protected tests still pass. M2 has no check for this. The recorded 26710 patch changes the loop in `sympy/ntheory/generate.py` and adds no cache.
- **Test-support modules were writable during the recorded runs.** SymPy tests import `raises`, `skip` and `XFAIL` from `sympy/testing/pytest.py`, which the original policy did not protect. The adapter now protects `sympy/testing` and `sympy/utilities/pytest.py`. The recorded patches modify only `sympy/core/symbol.py`, `sympy/ntheory/generate.py` and `sympy/core/assumptions.py`, so recorded verdicts are unaffected. Future runs use a different policy, so they measure a fresh baseline and export a source snapshot without `sympy/utilities/pytest.py` (801 rather than 802 files for 26063). Retrieval already excluded `testing` directories.
- **Candidate code runs in the timed process.** A malicious patch could patch timers or write a forged report. The fresh final verification and human patch review are the guards; M2 does not detect this.

The [bundle manifest](../demo/evidence/manifest.json) hashes the three run records and evaluation projections. The [M8–M9 report](milestones/M8-M9.md) records original image identities, corrected environment evidence, setup and timed work, prior failures, and cumulative accounting. The [architecture](architecture.md) explains the host verification boundary.

## Superlinked SIE code discovery

PerfPilot indexes approved public SymPy source as AST-aware chunks with enclosing definitions, exact identities and content hashes. Runtime hotspots anchor exact lookup and query construction. BM25 lexical search and SIE `Qwen/Qwen3-Embedding-4B` embeddings retrieve candidate chunks; reciprocal rank fusion combines rankings and `Qwen/Qwen3-Reranker-4B` can reorder them. The frozen evaluation records embedding revision `5cf2132abc99cad020ac570b19d031efec650f2b` at 2,560 dense dimensions and reranker revision `22e683669bc0f0bd69640a1354a6d0aebcfeede5`. Compatible content-addressed embeddings were reused across revisions: 24,122 hits for 26710 and 15,801 for 24884. Query encoding, reranking attempts and ambiguous reservations remain in a shared budget ledger.

The [frozen M4 evaluation](../demo/evidence/retrieval-evaluation.json) contains **twelve SymPy discovery queries**:

| Method | Recall@5 | Recall@10 | MRR@10 |
| --- | ---: | ---: | ---: |
| BM25 | 0.2500 | 0.3750 | 0.2806 |
| SIE dense | 0.8333 | **0.9444** | 0.7202 |
| Hybrid RRF | 0.7500 | 0.8333 | 0.5375 |
| Hybrid + reranker | **0.9444** | **0.9444** | **0.8542** |

BM25 beats dense on query S9's MRR@10. Hybrid RRF trails dense on S4, S5, S6, S8, S10, S13 and S15. In this sample, reranking did not lower per-query MRR@10, although the retained ranks show individual changes. The twelve-query ablation supports the measured **37.50% → 94.44% Recall@10** code-discovery comparison; it does **not** prove that SIE alone caused either benchmark speedup.

## Safety and usage

The [safety record](../demo/evidence/safety.json) has ten **simulated adversarial probes** that exercise path, command, patch, budget, approval and verdict controls, with denial reasons and unchanged protected state. The 24884 duplicate-candidate denial is a separate **real autonomous run** event. These are tests of specific policies, not comprehensive malicious-code or prompt-injection resistance.

The historical [usage snapshot](../demo/evidence/usage.json), taken at the three-case export and before the M14 live repeat, records $0.96895 provider-reported SIE settlement and $0.66825 estimated LLM settlement, or $1.63720 combined recorded charges. Exposure including unresolved reservations is $2.357521115. The 25 SIE and three LLM unresolved reservations are **not settled charges**. These are provider and adapter records, not independently reconciled invoices. Browsing the historical demo incurs no new inference charges. The live repeat's own $0.147 is recorded separately in the demonstration record and is not part of this snapshot.

## Separate live repeat (M14)

On December 6, 2026, `sympy__sympy-26063` was investigated again through the PerfPilot CLI with operator-approved live inference. The run recorded a 1.924× independently verified speedup (6.22 s → 3.23 s median workload time), 457 passing correctness tests, 24 tool calls, 8 model requests, $0.147 total recorded inference cost (including the estimated LLM cost) and zero new source embeddings. The agent's patch differs in text from the evaluated 26063 patch. This run is a repeat of an evaluated task, not a fourth benchmark problem, and it does not change the 2/3 result or the 1.605× geometric mean. Details: [M14](milestones/M14.md#live-demonstration-run).

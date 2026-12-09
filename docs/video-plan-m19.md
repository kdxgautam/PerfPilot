# Revised three-minute video plan: the fully Superlinked-powered run

Status: **plan only, not rendered.** The submitted [4-minute video](https://drive.google.com/file/d/1uv-8vjP9D5fEYYlJWH75eEoVkV3G1GpY/view) of the M14 run stays the submitted version, and its files (`artifacts/demo-video/`, `artifacts/video/final/`) are not modified.

## What footage exists

| Source | What it is | Use |
| --- | --- | --- |
| `docs/milestones/M19-evidence/stage1-a37e969c/terminal.txt` | The CLI's complete text output of run `a37e969c…`, with its own `+mm:ss` offsets. Committed and hash-listed in `SHA256SUMS`. | Terminal scenes, shown as a **recorded transcript** |
| `…/stage1-a37e969c/events.jsonl`, `candidate-2.patch`, `verification.json`, `accounting.json` | The recorded journal, the accepted patch, both verifications and the settled charges | Numbers and the diff |
| `docs/milestones/M19-evidence/stage1-audit/` | The 307-case differential and upstream-test audit | Audit claim |
| The deployed dashboard (revision `00007-qed`) and `docs/assets/m19/*.png` | Real UI serving the versioned `demo/evidence-m19/` bundle | Dashboard scenes; new stills and clips can be captured freely |
| `artifacts/demo/m14/live-26063.cast` and its derived footage | Screen recording of the **M14** OpenAI run | Only for the CLI menu and authorization flow, labeled as M14 |

There is **no screen recording or asciicast of the M19 run**, and `perfpilot replay` cannot play it (replay covers only the three evaluation runs). The plan therefore must not present any M19 terminal visual as a live screen capture.

### Honesty rules for this cut

1. M19 terminal scenes render lines from `terminal.txt` verbatim in a terminal frame, labeled on screen **"Recorded transcript of run a37e969c · not a screen capture"**. Time compression is labeled with the real `+mm:ss` span it covers (for example "+01:52 → +03:17 shown in 8 s").
2. Do not synthesize an asciicast with typing or timing effects from `events.jsonl`. If one is ever made, it must be labeled "reconstructed from the recorded log".
3. Any M14 footage reused for the menu or authorization keeps a "Recorded M14 run · OpenAI" label and is not narrated as the M19 run.
4. Narrate cost from the settled ledger: **$0.06941** ($0.06724 generation, settled from Superlinked billing headers, plus $0.00217 SIE). Do not zoom on the transcript's `+$0.0672, estimated` exposure line, which the CLI printed before settlement.
5. 2.106× is never called the best result of the evaluation. The three-case figures (2 of 3, 1.971×, 1.307×, geometric mean 1.605×) are stated separately, and the M19 run is "a separate run, not a fourth task".

## Scene plan (≈180 s at 30 fps)

| # | Time | Visual | Narration (draft) | Source of every figure |
| --- | --- | --- | --- | --- |
| 1 | 0:00–0:15 | Title card, then problem card (existing `problem` scene component) | "Making mature Python code faster is risky: find the real bottleneck, change it safely, and prove the speedup is real. PerfPilot is an autonomous performance engineer whose host code, not the model, decides what counts." | — |
| 2 | 0:15–0:30 | Transcript header: model, policy, authorized limits (lines 1–13) | "This run is fully Superlinked-powered. DeepSeek V4.1 Flash, with high reasoning on Superlinked SIE Serverless, drives both agent roles, and SIE handles code retrieval. A single-use authorization caps model spend at two dollars and allows zero new embeddings." | `terminal.txt` lines 1–13 |
| 3 | 0:30–0:45 | Transcript +00:22 → +02:11, baseline and profile result lines highlighted | "PerfPilot first measures untouched SymPy in Docker: 457 tests pass and the workload takes a median of 6.18 seconds. The profile's hottest function is matrix element access." | `baseline valid · 457 · median 6.1774 s`; `_getitem_RepMatrix 3.1016 s` |
| 4 | 0:45–1:05 | Transcript +02:11 → +03:17: `opportunities`, both SIE searches, `get_profile`, `get_call_context` | "Under the M19 policy, the host first analyzes caller chains in the profile. The agent then searches with SIE, including a query for code that calls the slow helper, and asks who calls whom, so it looks for why expensive work happens, not just where." | two `retrieval search … reranked · 8 hits` lines; `get_call_context` lines |
| 5 | 1:05–1:20 | Dashboard still `m19-summary.png` (hypothesis self-review table) | "It proposes three hypotheses and labels each as a root cause or a symptom. These reviews are advisory; only host verification decides." | `hypotheses proposed: H1, H2, H3`; review table |
| 6 | 1:20–1:35 | Transcript +03:43 denial line, then +05:02 `patch validated` | "Its first patch is malformed, and the host refuses it before any test runs. The second patch validates and touches only approved source." | `denied: Malformed patch hunk`; `patch validated 1a213d2c4c73` |
| 7 | 1:35–1:50 | Dashboard clip of the Patch tab (`m19-patch.png` or a fresh capture) | "The change collects both kinds of names in one traversal and adds a fast path for scalar indexing." | `candidate-2.patch` |
| 8 | 1:50–2:10 | Transcript +05:02 → +08:46, two verdict lines highlighted; then result card | "In fresh containers all 457 tests pass. PerfPilot then re-measures the original from a fresh baseline: 6.16 seconds down to 2.92, an independently confirmed 2.106 times speedup, with an observed band of 2.007 to 2.219." | `verification: accepted · 2.160×`; `independent confirmation: accepted · 2.106× · band 2.007×–2.219×`; fresh baseline 6.159 s → 2.924 s from `verification.json` |
| 9 | 2:10–2:25 | Dashboard `overview-live-run.png` (audit and limitations panel) | "A separate audit found the patched code identical to the original on 307 differential cases, and 655 upstream tests and 28 doctests pass. One limitation: the patch is labeled with an elimination hypothesis, but it does not implement that elimination. Twelve model requests cost under seven cents in total, and the patch was not applied to the repository." | annotation `audit`, `limitations`; $0.06941; 12 requests |
| 10 | 2:25–2:45 | Dashboard `evaluation.png` | "This is one run, reported apart from the evaluation. In the three-task SWE-fficiency evaluation, two of three were independently verified, at 1.971 and 1.307 times; the third was inconclusive and not claimed." | `overview.json` |
| 11 | 2:45–2:55 | Dashboard SIE ablation still (`artifacts/video/stills/evaluation-sie.png`, recapture from 00007) | "For code discovery, SIE found 94.4 percent of relevant code in the top ten results; keyword search found 37.5." | `retrieval-evaluation.json` |
| 12 | 2:55–3:00 | End card with dashboard URL and repository | "PerfPilot. Find the slow code, fix it, and prove the fix." | — |

Optional, if time allows: a 5 s insert in scene 9 that names the related results shown on the dashboard. "A different run reached 2.569 times but is not semantically equivalent, so we don't feature it."

## Production steps (none run yet)

1. Add `video/scenes/m19.json` and an `M19` constant block in `video/src/evidence.ts` sourced from `demo/evidence-m19/demonstrations.json` (run `a37e969c…`); keep the `M14` block and `final.json` unchanged.
2. Add a `transcript` visual type that renders a line range of `terminal.txt` verbatim with the required label; register a new `PerfPilotM19` composition so `PerfPilotDemo` still renders the original.
3. Extend `video/tools/check_claims.py` (or add a sibling) to check every M19 figure against `demo/evidence-m19` and the M19 evidence files before render.
4. Capture fresh stills and clips from revision `00007-qed` with `node tools/capture.mjs` (dashboard browsing, no execution).
5. Narration: `tools/narrate.py` calls a **paid** TTS API (Gnani) under its own ledger. It needs explicit operator approval before any request; alternatively record a human voice-over.
6. Render locally with `npx remotion render PerfPilotM19` (never with `--license-key`), check captions and every frame for host paths, and keep the output under a new file name.

# M15 python-tabulate evidence: both investigations INCONCLUSIVE

These are the standalone reports written by `perfpilot repo report` for the two
operator-approved live investigations of python-tabulate v0.10.0 (`3b4cd509…`). They were copied
unchanged from `artifacts/cli/custom/tabulate-format/reports/`; `SHA256SUMS` lists their digests.
The `candidate.patch` digests equal the recorded attempt digests.

**No speedup is claimed for either run.** Neither candidate passed independent host
confirmation, and neither run is part of the three-case evaluation, the evidence bundle or the
dashboard.

| Run | Host verdict | What happened |
| --- | --- | --- |
| [`0e700453…`](0e700453ecdf4b65a0d727bf0f1f9ea6/report.md) | **Inconclusive** (`final_verification_failed`) | Retrieval fell back to BM25 because of an SIE ceiling defect (fixed). The one candidate measured 1.621× against a 66-minute-old cached baseline, then 1.096× (band 0.994–1.146) on fresh confirmation. |
| [`ffc89788…`](ffc89788507d4a9ca6ed63c6c5d4e448/report.md) | **Inconclusive** (`candidate_budget`) | Real SIE dense retrieval and reranking, fresh baseline. Three candidates, all equivalent to run 1's change, measured 1.058×, 1.046× and 1.049×; every band crossed the 1.05× threshold. |

`report.md` labels model findings as model-generated and host verdicts as authoritative. Each
`candidate.patch` is for review only and was never applied to any repository. The patches modify
python-tabulate, which is MIT licensed; see [TABULATE-LICENSE.txt](TABULATE-LICENSE.txt).
Details are in [M15](../M15.md).

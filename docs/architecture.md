# Architecture

PerfPilot's host owns the benchmark specification, source scope, budgets, tool permissions and verdicts. One bounded LangGraph workflow uses two logical model roles. The model can investigate and propose patches; it cannot approve its own result or apply a patch to the host repository.

```mermaid
flowchart TD
    O[Trusted operator: approved benchmark, tests, workload, source scope, budgets] --> E[Docker execution environment]
    R[Untrusted public repository source] --> E
    E --> B[Untouched correctness and performance baseline]
    B --> P[Baseline-only runtime profile]
    R --> X[AST-aware source snapshot and index]
    X --> L[Exact symbol and source lookup]
    X --> M[BM25 lexical search]
    X --> S[SIE Qwen3 embeddings and content-addressed cache]
    M --> F[Reciprocal rank fusion]
    S --> F
    F --> Q[SIE Qwen3 reranker]
    P --> I[Investigation role]
    L --> I
    Q --> I
    I --> H[Model-generated, evidence-linked hypotheses]
    H --> G[Optimization role]
    G --> C[Model-generated candidate diff]
    C --> V[Host validation: paths, diff, budget and tool policy]
    V -->|allowed| T[Fresh isolated correctness and performance verification]
    V -->|denied| G
    T -->|feedback invalidates hypothesis| I
    T -->|candidate revision| G
    T -->|accepted initial result| Z[Independent verification of exact patch against refreshed baseline]
    Z -->|failed or inconclusive| D[Recorded unsuccessful verdict]
    Z -->|accepted| A[Recorded verified result awaiting human review]
    A --> U[External patch application: human decision]
    B & P & X & I & G & V & T & Z & D & A --> J[(Operator evidence and accounting stores)]
    J --> K[Audited, immutable historical demo bundle]
    K --> W[Read-only local API and React dashboard]
```

## Trust and execution boundaries

- **Trusted operator configuration.** `BenchmarkSpec` and workflow configuration fix the repository revision, image, workload, covering tests, allowed paths, source hashes and financial limits. Trusted setup stays outside timed callable execution. No agent tool can alter this configuration or approve source transmission.
- **Untrusted source and model output.** Public SymPy source is indexed and retrieved as data. Model hypotheses, references, tool arguments and unified diffs pass deterministic validation. A valid reference supports a finding; it does not make the model's reasoning authoritative.
- **SIE integration.** AST chunks preserve enclosing definitions and runtime identities. Exact lookup anchors known symbols; BM25 and Qwen3 embeddings discover related source; reciprocal rank fusion and a Qwen3 reranker order candidates. Query encoding and reranking use the shared broker and ledger. Exact-content embeddings can be reused across revisions when the full model and representation contract matches. If semantic retrieval degrades, that status is explicit.
- **Verification.** Docker containers isolate candidate evaluation from the host checkout. The M2 engine runs correctness and timing under fixed policies, including a 5% maximum coefficient of variation and 1.05× minimum speedup. A candidate is verified only after a fresh baseline and exact-patch confirmation. Failed correctness or performance feedback can route back to investigation; the workflow has fixed request, tool and candidate limits.
- **Presentation.** Historical evidence is exported through an operator-owned boundary. The demo bundle contains selected public source excerpts, generated patches and verdict records, not Docker images, embedding databases, credentials or raw provider continuation state. The API reads manifest-listed files only; replay advances through recorded events and never launches an agent.

The current system was evaluated on three specified SymPy tasks. It is not a general repository onboarding service, a public execution API, or a hostile-code sandbox. See [evaluation](evaluation.md) and [reproduction](reproduction.md).

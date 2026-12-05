# Third-party notices

PerfPilot's own source is distributed under the repository's [MIT license](LICENSE). The portable historical demo includes selected public SymPy source excerpts and generated unified diffs containing SymPy context lines. Those materials originate from `sympy/sympy` at these exact revisions:

| Benchmark | SymPy revision |
| --- | --- |
| `sympy__sympy-26063` | `93ceab17149ed2d92e614b1916803624f6577d32` |
| `sympy__sympy-26710` | `ce4fbc144c757f16bd3e80082ead6375a302de34` |
| `sympy__sympy-24884` | `ee255925dca1ac582644b8c88ebfcf89ef9bcf1f` |

The `LICENSE` file at all three revisions is byte-identical (SHA-256 `07a5e9819f727b4986ad2829c7a29a6320d42575f720eb24d71b7fef573a0286`). Its complete copyright notices, conditions, exceptions and disclaimer are included as [demo/evidence/SYMPY-LICENSE.txt](demo/evidence/SYMPY-LICENSE.txt). This includes SymPy's BSD-style terms and its notices for incorporated material. The release exporter includes only approved `sympy/` source paths; it does not redistribute the full SymPy repository, benchmark images, dependency wheels or reference solutions.

The React and Python dependencies are resolved through `frontend/pnpm-lock.yaml` and `uv.lock` under their respective upstream licenses. They are installed separately and are not copied into `demo/evidence/`. Superlinked SIE is an external inference service used in the recorded evaluation; its models and service code are not redistributed here. OpenAI model output is presented only as retained structured investigation findings and generated candidate artifacts, with host verdicts authoritative.

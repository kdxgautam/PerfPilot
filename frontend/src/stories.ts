/**
 * Plain-English summaries of each benchmark task. Every sentence restates the recorded
 * profile findings, the generated patch or the host verdict for that task; numbers shown
 * next to these summaries always come from the evidence API, not from this file.
 */
export type Story = { title: string; area: string; problem: string; change: string; outcome?: string }

export const STORIES: Record<string, Story> = {
  'sympy__sympy-26063': {
    title: 'Faster name checks when solving matrices',
    area: 'sympy/core/symbol.py',
    problem:
      'Solving a matrix equation spent almost all of its time in one helper, uniquely_named_symbol. ' +
      'To avoid name collisions it scanned every matrix entry twice: once for symbols and once for undefined functions.',
    change: 'The patch collects both kinds of names in a single pass, so each entry is read and traversed once.',
  },
  'sympy__sympy-26710': {
    title: 'Tighter loops in the prime-counting function',
    area: 'sympy/ntheory/generate.py',
    problem:
      'Counting primes spent nearly all of its time inside _primepi. Its nested loops update lists, ' +
      'and the inner loop checks a branch condition on every iteration.',
    change:
      'The patch splits the inner loop where the branch condition changes, so each half performs one kind of update, ' +
      'and computes the shared division once per outer iteration.',
  },
  'sympy__sympy-24884': {
    title: 'Fewer shuffles during assumption inference',
    area: 'sympy/core/assumptions.py',
    problem:
      'Assumption inference (_ask) was the top hotspot, partly because it shuffled every new batch of prerequisite facts, ' +
      'including batches with zero or one item.',
    change: 'The patch skips the shuffle when a batch has at most one item.',
    outcome:
      'Every correctness test passed, but the range of measured speedups crossed the 1.05× acceptance threshold, ' +
      'so the host recorded the result as inconclusive. The agent then resubmitted the same patch, and the host denied the duplicate.',
  },
}

export const PIPELINE = [
  { id: 'problem', title: 'Problem', text: 'Run the workload and its tests in Docker, then profile where the time goes.' },
  { id: 'discovery', title: 'Discovery', text: 'The agent searches the code with SIE and reads the hottest functions.' },
  { id: 'optimization', title: 'Optimization', text: 'The agent proposes one small patch tied to a recorded hypothesis.' },
  { id: 'verification', title: 'Verification', text: 'The host reruns the tests and benchmarks, then confirms again from a fresh baseline.' },
  { id: 'result', title: 'Result', text: 'Only a confirmed patch is accepted. A person decides whether to apply it.' },
] as const

export type PhaseId = typeof PIPELINE[number]['id']

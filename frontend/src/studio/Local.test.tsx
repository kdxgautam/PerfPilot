import { afterEach, expect, test, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { LocalRepositories, type LocalRepo } from './Local'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

const repo = (status: Partial<LocalRepo['status']> = {}): LocalRepo => ({
  id: 'local-widget-abc123', name: 'widget', path: 'repositories/widget',
  git: { available: true, problems: [], revision: '8'.repeat(40), branch: 'main', clean: true, changes: 0, remote: 'acme/widget' },
  inspection: { files_scanned: 9, truncated: false, python_files: 3, packages: ['widget'], top_level_modules: [], layout: 'flat', manifests: ['pyproject.toml', 'requirements.txt'], project_name: 'widget', requires_python: '>=3.9', dependencies: [], test_extras: ['test'], test_dirs: ['tests'], test_files: 1, pytest_config: ['conftest.py'], benchmarks: ['benchmarks/bench_total.py'], dockerfiles: ['Dockerfile'], compatible: true },
  status: { configured: false, image_built: false, workload_edited: false, config_valid: false, config_error: null, registered: false, revision_drift: null, identity: null, ...status },
})

function serve(state: { repo: LocalRepo }, calls: { path: string; body?: unknown }[]) {
  const reply = (v: object) => ({ ok: true, json: async () => v })
  vi.stubGlobal('fetch', vi.fn(async (raw: string, init?: RequestInit) => {
    const path = String(raw).replace('/api/v1/studio/', '')
    calls.push({ path, body: init?.body ? JSON.parse(String(init.body)) : undefined })
    if (path === 'local') return reply({ items: [state.repo] })
    if (path.endsWith('/config') && !init?.body) return reply({ files: {} })
    if (path.endsWith('/analysis')) return reply({ proposal: { dockerfile: 'FROM python:3.12-slim\nCOPY source/ /w/\n', workload: '# PERFPILOT-TEMPLATE\n', config: '[task]\n', python_version: '3.12' }, previews: { 'benchmarks/bench_total.py': 'import widget\n' }, ai_assistance: 'not implemented' })
    if (path.endsWith('/config')) { state.repo = repo({ configured: true, config_valid: true, identity: { image_id: null, revision: '8'.repeat(40) } }); return reply({ valid: true, problems: [], notes: ['image.id is set after Studio builds the image.'] }) }
    if (path.endsWith('/build-plan')) return reply({ plan_sha256: 'p'.repeat(64), tag: 'perfpilot-local/local-widget-abc123:888888888888', source: 'repositories/widget', revision: '8'.repeat(40), context_files: 6, context_bytes: 30720, dockerfile: 'FROM python:3.12-slim\n', base_images: [{ reference: 'python:3.12-slim', present_locally: true }], network: 'Docker default build network', isolation: 'Classic build API', limits: { timeout_seconds: 1800, memory_bytes: 4 * 1024 ** 3, log_tail_bytes: 4096 }, confirmation_phrase: 'build abc123' })
    throw new Error(`Unexpected request ${path}`)
  }))
}

test('discovery, analysis, save and a typed build approval', async () => {
  const calls: { path: string; body?: unknown }[] = []
  const state = { repo: repo() }
  serve(state, calls)
  const run = vi.fn()
  render(<LocalRepositories csrf="c" busy={false} job={null} run={run} onRegistered={() => {}} onUse={() => {}} />)
  await screen.findByRole('button', { name: 'Prepare' })
  expect(screen.getByText('acme/widget')).toBeTruthy()
  expect(screen.getByText('clean')).toBeTruthy()
  expect(screen.getByText(/1 test files · 1 benchmark files · 1 Dockerfiles/)).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Prepare' }))
  expect(screen.getByText(/pyproject.toml, requirements.txt · requires-python >=3.9/)).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Analyze repository' }))
  const docker = await screen.findByLabelText('Dockerfile') as HTMLTextAreaElement
  expect(docker.value).toContain('COPY source/')
  fireEvent.change(screen.getByLabelText('workload.py'), { target: { value: 'def workload():\n    pass\n' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save configuration' }))
  await screen.findByText('Files are valid.')
  const saved = calls.find(c => c.path.endsWith('/config') && c.body)
  expect(saved?.body).toEqual({ dockerfile: 'FROM python:3.12-slim\nCOPY source/ /w/\n', workload: 'def workload():\n    pass\n', config: '[task]\n' })
  await waitFor(() => expect(screen.getByRole('button', { name: 'Review build plan' })).toBeTruthy())
  fireEvent.click(screen.getByRole('button', { name: 'Review build plan' }))
  await screen.findByText(/6 files · 30,720 bytes/)
  const build = screen.getByRole('button', { name: 'Prepare Docker image' })
  expect(build.hasAttribute('disabled')).toBe(true)
  fireEvent.change(screen.getByLabelText(/Type build abc123 to build/), { target: { value: 'build abc123' } })
  expect(build.hasAttribute('disabled')).toBe(false)
  fireEvent.click(build)
  expect(run).toHaveBeenCalledTimes(1)
})

test('only a registered repository can continue into the guided workflow', async () => {
  serve({ repo: repo({ configured: true, image_built: true, workload_edited: true, config_valid: true, registered: true, identity: { image_id: 'sha256:' + 'a'.repeat(64), revision: '8'.repeat(40) } }) }, [])
  const onUse = vi.fn()
  render(<LocalRepositories csrf="c" busy={false} job={null} run={vi.fn()} onRegistered={() => {}} onUse={onUse} />)
  fireEvent.click(await screen.findByRole('button', { name: 'Prepare' }))
  fireEvent.click(screen.getByRole('button', { name: 'Continue in the guided workflow' }))
  expect(onUse).toHaveBeenCalledWith('local-widget-abc123')
  cleanup()
  serve({ repo: repo({ configured: true }) }, [])
  render(<LocalRepositories csrf="c" busy={false} job={null} run={vi.fn()} onRegistered={() => {}} onUse={onUse} />)
  fireEvent.click(await screen.findByRole('button', { name: 'Prepare' }))
  expect(screen.queryByRole('button', { name: 'Continue in the guided workflow' })).toBeNull()
  expect(screen.getByText(/Edit workload.py first/)).toBeTruthy()
})

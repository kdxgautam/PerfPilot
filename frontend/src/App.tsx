import { lazy, Suspense, useEffect, useState } from 'react'
import { Link, Navigate, NavLink, Route, Routes, useLocation } from 'react-router'
import { Activity } from 'lucide-react'
import { Evaluation } from './pages/Evaluation'
import { InvestigationPage } from './pages/Investigation'
import { Investigations } from './pages/Investigations'
import { Overview } from './pages/Overview'
import { Safety } from './pages/Safety'
import { useOperatingMode } from './api'

const ReplayPage = lazy(() => import('./workspace/Replay').then(m => ({ default: m.ReplayPage })))
const StudioPage = lazy(() => import('./studio/Studio').then(m => ({ default: m.StudioPage })))

export const REPOSITORY_URL = 'https://github.com/kdxgautam/PerfPilot'

function GitHubMark() {
  return <svg width="16" height="16" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z" /></svg>
}

const NAV = [
  { to: '/', label: 'Overview', end: true },
  { to: '/investigations', label: 'Investigations' },
  { to: '/evaluation', label: 'Evaluation' },
  { to: '/safety', label: 'Safety' },
]

/** Scroll to the top on navigation, or to an anchor once the page has rendered it. */
function useScrollTarget() {
  const { pathname, hash } = useLocation()
  useEffect(() => {
    if (!hash) { window.scrollTo(0, 0); return }
    let tries = 0
    const timer = window.setInterval(() => {
      const target = document.getElementById(decodeURIComponent(hash.slice(1)))
      if (target || ++tries > 40) {
        window.clearInterval(timer)
        target?.scrollIntoView({ block: 'start' })
      }
    }, 50)
    return () => window.clearInterval(timer)
  }, [pathname, hash])
}

function Shell({ children }: { children: React.ReactNode }) {
  useScrollTarget()
  const pathname = useLocation().pathname
  const wide = /\/replay\/?$/.test(pathname) || pathname === '/studio'
  // The operating mode comes from the health endpoint. The public deployment never asks for a session.
  const local = useOperatingMode().data === 'local_operator'
  const [session, setSession] = useState(false)
  useEffect(() => {
    if (!local) return
    const check = () => { fetch('/api/v1/studio/session').then(response => setSession(response.ok)).catch(() => setSession(false)) }
    check()
    window.addEventListener('perfpilot-studio-session', check)
    return () => window.removeEventListener('perfpilot-studio-session', check)
  }, [pathname, local])
  const studio = local && session
  return <div className={`app${wide ? ' wide' : ''}`}>
    <a className="skip" href="#main">Skip to content</a>
    <header className="topbar">
      <div className="topbar-inner">
        <Link to="/" className="brand" aria-label="PerfPilot home"><span className="brand-mark"><Activity size={16} aria-hidden /></span>PerfPilot</Link>
        <nav className="nav" aria-label="Primary">
          {studio && <NavLink to="/studio" className={({ isActive }) => isActive ? 'active' : undefined}>New investigation</NavLink>}
          {NAV.map(item => <NavLink key={item.to} to={item.to} end={item.end} className={({ isActive }) => isActive ? 'active' : undefined}>{item.label}</NavLink>)}
        </nav>
        <span className="mode" title={studio ? 'Local operator session' : 'This dashboard only reads recorded evidence. It starts no model, search or Docker work.'}>{studio ? 'Local Studio' : 'Read-only · recorded evidence'}</span>
        <a className="repo-link" href={REPOSITORY_URL} target="_blank" rel="noopener noreferrer" aria-label="PerfPilot source code on GitHub (opens in a new tab)"><GitHubMark /><span>GitHub</span></a>
      </div>
    </header>
    <main id="main" className="content">{children}</main>
    <footer className="footer">
      <span>{studio && pathname === '/studio' ? 'Live activity comes from the local CLI journal. Host verdicts are authoritative.' : 'Every number on this site is read from a hash-checked evidence bundle. Model findings are labeled; host verdicts are authoritative.'}</span>
      <a className="text-link" href={REPOSITORY_URL} target="_blank" rel="noopener noreferrer"><GitHubMark />Source code and documentation on GitHub</a>
    </footer>
  </div>
}

export default function App() {
  return <Shell><Suspense fallback={<div className="state">Loading workspace…</div>}><Routes>
    <Route path="/" element={<Overview />} />
    <Route path="/investigations" element={<Investigations />} />
    <Route path="/investigations/:runId" element={<InvestigationPage />} />
    <Route path="/investigations/:runId/replay" element={<ReplayPage />} />
    <Route path="/studio" element={<StudioPage />} />
    <Route path="/evaluation" element={<Evaluation />} />
    <Route path="/safety" element={<Safety />} />
    <Route path="/retrieval" element={<Navigate replace to="/evaluation#retrieval" />} />
    <Route path="/usage" element={<Navigate replace to="/safety#budget" />} />
    <Route path="*" element={<div className="state">Page not found. <Link className="text-link" to="/">Return to the overview</Link>.</div>} />
  </Routes></Suspense></Shell>
}

export { status } from './format'
export { Diff, Measurement, Timeline } from './pages/Investigation'
export { Charges } from './pages/Safety'
